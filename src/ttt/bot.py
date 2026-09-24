"""Telegram handlers: routing, access control, user menus and the admin panel."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from telethon import Button, TelegramClient, events, types

from . import fmt
from .config import GIB, Config
from .db import AUTHORIZED, BANNED, Database, User
from .history_menu import HistoryMenu
from .i18n import LANGS, t, variants
from .jobs import JobManager
from .storage import Storage
from .torrent.fetch import fetch_torrent
from .torrent.validate import (
    extract_link,
    parse_magnet,
    parse_torrent_bytes,
)

log = logging.getLogger(__name__)

USERS_PER_PAGE = 8
KEYBOARD_BUTTONS = ("btn_send", "btn_search", "btn_history", "btn_lang", "btn_users",
                    "btn_storage", "btn_search_sites", "btn_pick")
PICK_BUTTON_ID = 1


@dataclass(frozen=True)
class Target:
    """A Telegram user the admin wants to act on."""

    id: int
    username: str | None = None
    first_name: str | None = None


class Bot:
    def __init__(self, cfg: Config, db: Database, client: TelegramClient,
                 jobs: JobManager, storage: Storage, history_menu: HistoryMenu,
                 search_menu=None, search_admin=None):
        self.cfg = cfg
        self.db = db
        self.client = client
        self.jobs = jobs
        self.storage = storage
        self.history_menu = history_menu
        self.search_menu = search_menu
        self.search_admin = search_admin
        self._admin_input: str | None = None  # "allow" | "ban" | "limit"
        # each user's last "Send torrent" tap + prompt, handed to their next download
        self._prompts: dict[int, list[int]] = {}

    def register(self) -> None:
        self.client.add_event_handler(self._on_message, events.NewMessage(incoming=True))
        self.client.add_event_handler(self._on_callback, events.CallbackQuery())
        self.client.add_event_handler(self._on_raw, events.Raw(types.UpdateNewMessage))

    # --- access -------------------------------------------------------------

    def is_admin(self, user_id: int | None) -> bool:
        return user_id == self.cfg.admin_id

    async def _allowed_user(self, user_id: int | None) -> User | None:
        """The user's record if they may use the bot, else None (and we stay silent)."""
        if user_id is None:
            return None
        user = await self.db.get_user(user_id)
        if self.is_admin(user_id):
            if user is None or user.status != AUTHORIZED:
                await self.db.set_status(user_id, AUTHORIZED)
                user = await self.db.get_user(user_id)
            return user
        return user if user is not None and user.status == AUTHORIZED else None

    # --- keyboards ----------------------------------------------------------

    def _main_keyboard(self, lang: str | None, admin: bool):
        rows = [[Button.text(t(lang, "btn_send"), resize=True, persistent=True),
                 Button.text(t(lang, "btn_search"))],
                [Button.text(t(lang, "btn_history")), Button.text(t(lang, "btn_lang"))]]
        if admin:
            rows.append([Button.text(t(lang, "btn_users")), Button.text(t(lang, "btn_storage"))])
            rows.append([Button.text(t(lang, "btn_search_sites")), Button(
                types.KeyboardButton(t(lang, "btn_pick"), types.InputButtonTypeRequestPeer(
                    button_id=PICK_BUTTON_ID,
                    peer_type=types.RequestPeerTypeUser(bot=False),
                    max_quantity=1,
                    name_requested=True,
                    username_requested=True,
                )),
                resize=None, single_use=None, selective=None, persistent=None, placeholder=None,
            )])
        return rows

    @staticmethod
    def _lang_buttons():
        return [[Button.inline(t(code, "lang_name"), f"lang:{code}".encode()) for code in LANGS]]

    async def _send(self, chat_id: int, text: str, **kwargs):
        return await self.client.send_message(chat_id, text, parse_mode="html",
                                              link_preview=False, **kwargs)

    # --- messages -----------------------------------------------------------

    async def _on_message(self, event: events.NewMessage.Event) -> None:
        if not event.is_private:
            return
        user = await self._allowed_user(event.sender_id)
        if user is None:
            return  # unknown and banned users are ignored completely
        sender = await event.get_sender()
        if sender is not None and (sender.username != user.username
                                   or sender.first_name != user.first_name):
            await self.db.update_names(user.id, sender.username, sender.first_name)
        admin = self.is_admin(user.id)
        lang = user.lang
        text = (event.raw_text or "").strip()
        command = text.split(maxsplit=1)[0].split("@")[0].lower() if text.startswith("/") else ""

        try:
            if command == "/start":
                await self._start(event, user)
                return
            if command == "/lang" or text in variants("btn_lang"):
                await event.respond(t(lang, "choose_lang"), buttons=self._lang_buttons())
                return
            if command == "/cancel":
                await self._cancel(event, user)
                return
            if command == "/history" or text in variants("btn_history"):
                await self.history_menu.open(event.chat_id, user)
                return
            if self.search_menu is not None and (command == "/search"
                                                 or text in variants("btn_search")):
                await self.search_menu.open(event.chat_id, user)
                return
            if admin and await self._admin_message(event, user, text, command):
                return
            if text in variants("btn_send"):
                msg = await event.respond(t(lang, "send_prompt"))
                # deleted after the usual delay if unused; otherwise with the download
                await self.jobs.ephemeral(event.chat_id, [event.id, msg.id])
                self._prompts[user.id] = [event.id, msg.id]
                return
            if self._is_search_query(event, user, text, command):
                await self.search_menu.on_query(event, user, text)
                return
            await self._torrent_input(event, user, text)
        except Exception:
            log.exception("handling message from %s failed", user.id)
            await event.respond(t(lang, "err_internal"))

    def _is_search_query(self, event, user: User, text: str, command: str) -> bool:
        """Plain typed text while a search waits for a name. Never commands, keyboard
        buttons, links, files, forwards or contacts: those keep their usual meaning."""
        if self.search_menu is None or not self.search_menu.awaiting_query(user.id):
            return False
        message = event.message
        if command or message.document is not None or message.fwd_from is not None \
                or isinstance(message.media, types.MessageMediaContact):
            return False
        if extract_link(text) is not None:
            return False
        return not any(text in variants(key) for key in KEYBOARD_BUTTONS)

    async def _start(self, event, user: User) -> None:
        if user.lang is None:
            await event.respond(t(None, "choose_lang") + "\n" + t("fa", "choose_lang"),
                                buttons=self._lang_buttons())
            return
        await self._welcome(event.chat_id, user.lang, self.is_admin(user.id))

    async def _welcome(self, chat_id: int, lang: str, admin: bool) -> None:
        text = t(lang, "welcome", delay=fmt.duration(self.cfg.cleanup_delay, lang))
        if admin:
            text += "\n\n" + t(lang, "help_admin")
        await self._send(chat_id, text, buttons=self._main_keyboard(lang, admin))

    async def _cancel(self, event, user: User) -> None:
        if self.search_menu is not None and self.search_menu.active(user.id):
            await self.search_menu.end(user.id)  # close the search only, not a download
            return
        if self.is_admin(user.id) and self._admin_input:
            self._admin_input = None
            await event.respond(t(user.lang, "input_cancelled"))
            return
        if not self.jobs.cancel_user(user.id):
            msg = await event.respond(t(user.lang, "nothing_to_cancel"))
            await self.jobs.ephemeral(event.chat_id, [event.id, msg.id])

    async def _torrent_input(self, event, user: User, text: str) -> None:
        lang = user.lang or "en"
        message = event.message
        max_bytes = self.cfg.max_torrent_file_bytes

        if message.document is not None:
            name = (event.file.name or "").lower()
            mime = (event.file.mime_type or "").lower()
            if not (name.endswith(".torrent") or mime == "application/x-bittorrent"):
                await self._reject(event, lang, "err_not_torrent")
                return
            if (event.file.size or 0) > max_bytes:
                await self._reject(event, lang, "err_torrent_too_big")
                return

            async def from_file():
                data = await self.client.download_media(message, file=bytes)
                return parse_torrent_bytes(data or b"", max_bytes)

            await self.jobs.submit(user.id, event.chat_id, lang, event.id, from_file,
                                   extra_msgs=self._prompts.pop(user.id, []))
            return

        link = extract_link(text)
        if link is None:
            await self._reject(event, lang, "err_not_torrent")
            return
        kind, value = link

        async def from_link():
            if kind == "magnet":
                return parse_magnet(value)
            return await fetch_torrent(value, max_bytes)

        await self.jobs.submit(user.id, event.chat_id, lang, event.id, from_link,
                               extra_msgs=self._prompts.pop(user.id, []))

    async def _reject(self, event, lang: str, key: str) -> None:
        msg = await event.respond(t(lang, key))
        await self.jobs.ephemeral(event.chat_id, [event.id, msg.id])

    # --- admin: messages ----------------------------------------------------

    async def _admin_message(self, event, user: User, text: str, command: str) -> bool:
        """Handle admin-only input. Returns True if the message was consumed."""
        lang = user.lang
        arg = text.split(maxsplit=1)[1].strip() if command and " " in text else ""

        if command == "/help":
            await event.respond(t(lang, "help_admin"))
            return True
        if self.search_admin is not None and (command == "/sites"
                                              or text in variants("btn_search_sites")):
            await self.search_admin.open(event.chat_id, lang)
            return True
        if command == "/users" or text in variants("btn_users"):
            await self._show_users(event.chat_id, lang, page=0)
            return True
        if command == "/storage" or text in variants("btn_storage"):
            await self._show_storage(event.chat_id, lang)
            return True
        if command in ("/allow", "/ban", "/unban"):
            action = {"/allow": "allow", "/ban": "ban", "/unban": "allow"}[command]
            target = None
            if arg:
                target = _parse_id(arg)
                if target is None:
                    await event.respond(t(lang, "bad_user_id"))
                    return True
            elif event.message.is_reply:
                replied = await event.message.get_reply_message()
                target = await self._target_from(replied) if replied else None
                if target == "hidden":
                    await event.respond(t(lang, "forward_hidden"))
                    return True
            if target is None:
                self._admin_input = action
                await event.respond(t(lang, f"ask_user_{action}"))
                return True
            await self._apply(event.chat_id, lang, action, target)
            return True

        if self._admin_input == "limit":
            await self._set_limit(event, lang, text)
            return True
        if self._admin_input in ("allow", "ban"):
            target = await self._target_from(event.message)
            if target == "hidden":
                await event.respond(t(lang, "forward_hidden"))
            elif target is None:
                await event.respond(t(lang, "bad_user_id"))
            else:
                action, self._admin_input = self._admin_input, None
                await self._apply(event.chat_id, lang, action, target)
            return True

        # A forwarded message or shared contact identifies a user, unless it
        # carries a torrent (the admin may want to download that instead).
        has_torrent = event.message.document is not None or extract_link(text) is not None
        if not has_torrent and (event.message.fwd_from or isinstance(
                event.message.media, types.MessageMediaContact)):
            target = await self._target_from(event.message)
            if target == "hidden":
                await event.respond(t(lang, "forward_hidden"))
                return True
            if target is not None:
                await self._show_card(event.chat_id, lang, target)
                return True
        return False

    async def _target_from(self, message) -> Target | str | None:
        """Find the user a message points at: typed ID, forward or contact card."""
        media = message.media
        if isinstance(media, types.MessageMediaContact) and media.user_id:
            return Target(media.user_id, None, media.first_name or None)
        fwd = message.fwd_from
        if fwd is not None:
            if isinstance(fwd.from_id, types.PeerUser):
                sender = message.forward.sender if message.forward else None
                return Target(fwd.from_id.user_id, getattr(sender, "username", None),
                              getattr(sender, "first_name", None))
            if fwd.from_name:
                return "hidden"
            return None
        return _parse_id(message.raw_text or "")

    async def _on_raw(self, update: types.UpdateNewMessage) -> None:
        """Contact picker result (a service message, which NewMessage skips)."""
        msg = update.message
        if not isinstance(msg, types.MessageService):
            return
        action = msg.action
        if not isinstance(action, (types.MessageActionRequestedPeerSentMe,
                                   types.MessageActionRequestedPeer)):
            return
        sender = msg.from_id.user_id if isinstance(msg.from_id, types.PeerUser) else None
        if sender is None and isinstance(msg.peer_id, types.PeerUser):
            sender = msg.peer_id.user_id
        if not self.is_admin(sender):
            return
        admin = await self.db.get_user(self.cfg.admin_id)
        lang = admin.lang if admin else None
        for peer in action.peers:
            if isinstance(peer, types.RequestedPeerUser):
                target = Target(peer.user_id, peer.username, peer.first_name)
            elif isinstance(peer, types.PeerUser):
                target = Target(peer.user_id)
            else:
                continue
            await self._show_card(self.cfg.admin_id, lang, target)

    # --- admin: users -------------------------------------------------------

    async def _apply(self, chat_id: int, lang: str | None, action: str, target: Target) -> None:
        if self.is_admin(target.id):
            await self._send(chat_id, t(lang, "cant_target_admin"))
            return
        if action == "allow":
            existing = await self.db.get_user(target.id)
            await self.db.set_status(target.id, AUTHORIZED, target.username, target.first_name)
            await self._send(chat_id, t(lang, "user_authorized", id=target.id))
            if existing is None or existing.status != AUTHORIZED:
                try:  # works only if they have talked to the bot before
                    await self._send(target.id, t(existing.lang if existing else None,
                                                  "granted_notice"))
                except Exception:
                    log.info("could not notify %s about access", target.id)
        elif action == "ban":
            await self.db.set_status(target.id, BANNED, target.username, target.first_name)
            await self.db.clear_history(target.id)
            self.jobs.cancel_user(target.id)
            await self._send(chat_id, t(lang, "user_banned", id=target.id))
        elif action == "remove":
            await self.db.delete_user(target.id)
            self.jobs.cancel_user(target.id)
            await self._send(chat_id, t(lang, "user_removed", id=target.id))
        await self._show_card(chat_id, lang, target)

    def _card(self, lang: str | None, target: Target, user: User | None):
        username = (user.username if user and user.username else target.username)
        first_name = (user.first_name if user and user.first_name else target.first_name)
        status = user.status if user else None
        text = t(lang, "user_card",
                 name=fmt.esc(first_name or target.id),
                 id=target.id,
                 username=f"@{fmt.esc(username)}" if username else "—",
                 status=t(lang, f"status_{status}" if status else "status_unknown"))
        uid = target.id
        row = []
        if status != AUTHORIZED:
            key = "btn_unban" if status == BANNED else "btn_authorize"
            row.append(Button.inline(t(lang, key), f"adm:do:allow:{uid}".encode()))
        if status != BANNED:
            row.append(Button.inline(t(lang, "btn_ban"), f"adm:do:ban:{uid}".encode()))
        if status is not None:
            row.append(Button.inline(t(lang, "btn_remove"), f"adm:do:remove:{uid}".encode()))
        buttons = [row, [Button.inline(t(lang, "btn_back"), b"adm:users:0")]]
        return text, buttons

    async def _show_card(self, chat_id: int, lang: str | None, target: Target,
                         edit_msg: int | None = None) -> None:
        text, buttons = self._card(lang, target, await self.db.get_user(target.id))
        if edit_msg is not None:
            await self.client.edit_message(chat_id, edit_msg, text, buttons=buttons,
                                           parse_mode="html")
        else:
            await self._send(chat_id, text, buttons=buttons)

    async def _users_view(self, lang: str | None, page: int):
        total = await self.db.count_users()
        pages = max(1, -(-total // USERS_PER_PAGE))
        page = min(max(page, 0), pages - 1)
        users = await self.db.list_users(page * USERS_PER_PAGE, USERS_PER_PAGE)
        buttons = []
        for u in users:
            icon = "👑" if self.is_admin(u.id) else ("✅" if u.status == AUTHORIZED else "⛔")
            label = f"{icon} {u.id}" + (f" @{u.username}" if u.username else "")
            buttons.append([Button.inline(label, f"adm:user:{u.id}".encode())])
        nav = []
        if page > 0:
            nav.append(Button.inline(t(lang, "btn_prev"), f"adm:users:{page - 1}".encode()))
        if page < pages - 1:
            nav.append(Button.inline(t(lang, "btn_next"), f"adm:users:{page + 1}".encode()))
        if nav:
            buttons.append(nav)
        buttons.append([Button.inline(t(lang, "btn_add_id"), b"adm:add"),
                        Button.inline(t(lang, "btn_ban_id"), b"adm:banid")])
        text = t(lang, "users_title", count=total) if total else t(lang, "users_empty")
        return text, buttons

    async def _show_users(self, chat_id: int, lang: str | None, page: int) -> None:
        text, buttons = await self._users_view(lang, page)
        await self._send(chat_id, text, buttons=buttons)

    # --- admin: storage -----------------------------------------------------

    async def _storage_view(self, lang: str | None):
        snap = await self.storage.snapshot()
        text = t(lang, "storage_title",
                 limit=fmt.size(snap.limit) if snap.limit else t(lang, "limit_none"),
                 free=fmt.size(snap.disk_free), used=fmt.size(snap.used),
                 reserved=fmt.size(snap.reserved), capacity=fmt.size(snap.capacity),
                 available=fmt.size(snap.available))
        buttons = [[Button.inline(t(lang, "btn_set_limit"), b"adm:limit"),
                    Button.inline(t(lang, "btn_clear_limit"), b"adm:nolimit")],
                   [Button.inline(t(lang, "btn_refresh"), b"adm:storage")]]
        return text, buttons

    async def _show_storage(self, chat_id: int, lang: str | None) -> None:
        text, buttons = await self._storage_view(lang)
        await self._send(chat_id, text, buttons=buttons)

    async def _set_limit(self, event, lang: str | None, text: str) -> None:
        try:
            gb = float(text.replace(",", ".").replace("٫", "."))
        except ValueError:
            gb = -1
        if not 0 < gb < 10**6:
            await event.respond(t(lang, "bad_limit"))
            return
        self._admin_input = None
        await self.storage.set_limit(int(gb * GIB))
        await event.respond(t(lang, "limit_set", limit=fmt.size(gb * GIB)))
        await self._show_storage(event.chat_id, lang)
        await self.jobs.pump()

    # --- callbacks ----------------------------------------------------------

    async def _on_callback(self, event: events.CallbackQuery.Event) -> None:
        user = await self._allowed_user(event.sender_id)
        if user is None:
            await event.answer()
            return
        data = event.data.decode(errors="ignore")
        lang = user.lang
        try:
            if data.startswith("lang:"):
                code = data[5:]
                if code in LANGS:
                    await self.db.set_lang(user.id, code)
                    await event.edit(t(code, "lang_set"))
                    await self._welcome(event.chat_id, code, self.is_admin(user.id))
                await event.answer()
            elif data.startswith("job:"):
                _, action, job_id = data.split(":")
                if action == "ok":
                    self.jobs.confirm(int(job_id), user.id)
                elif action == "x":
                    self.jobs.cancel(int(job_id), user.id)
                await event.answer()
            elif data.startswith("h:"):
                await self.history_menu.on_callback(event, user)
            elif data.startswith("s:") and self.search_menu is not None:
                await self.search_menu.on_callback(event, user)
            elif data.startswith("sa:") and self.is_admin(user.id) \
                    and self.search_admin is not None:
                await self.search_admin.on_callback(event, lang)
            elif data.startswith("adm:") and self.is_admin(user.id):
                await self._admin_callback(event, lang, data[4:])
            else:
                await event.answer()
        except Exception:
            log.exception("callback %r failed", data)
            await event.answer(t(lang, "err_internal"), alert=True)

    async def _admin_callback(self, event, lang: str | None, data: str) -> None:
        parts = data.split(":")
        match parts:
            case ["users", page]:
                text, buttons = await self._users_view(lang, int(page))
                await event.edit(text, buttons=buttons, parse_mode="html")
            case ["user", uid]:
                await self._show_card(event.chat_id, lang, Target(int(uid)),
                                      edit_msg=event.message_id)
            case ["do", action, uid] if action in ("allow", "ban", "remove"):
                await self._apply(event.chat_id, lang, action, Target(int(uid)))
            case ["add"]:
                self._admin_input = "allow"
                await self._send(event.chat_id, t(lang, "ask_user_allow"))
            case ["banid"]:
                self._admin_input = "ban"
                await self._send(event.chat_id, t(lang, "ask_user_ban"))
            case ["storage"]:
                text, buttons = await self._storage_view(lang)
                await event.edit(text, buttons=buttons, parse_mode="html")
            case ["limit"]:
                self._admin_input = "limit"
                await self._send(event.chat_id, t(lang, "ask_limit"))
            case ["nolimit"]:
                await self.storage.set_limit(None)
                await self._send(event.chat_id, t(lang, "limit_cleared"))
                text, buttons = await self._storage_view(lang)
                await event.edit(text, buttons=buttons, parse_mode="html")
                await self.jobs.pump()
        await event.answer()


def _parse_id(text: str) -> Target | None:
    text = text.strip()
    if re.fullmatch(r"\d{1,20}", text) and 0 < int(text) < 2**63:
        return Target(int(text))
    return None
