from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import discord


BACKUP_VERSION = 1


@dataclass
class BackupRestoreReport:
    roles_created: int = 0
    roles_existing: int = 0
    channels_created: int = 0
    channels_existing: int = 0
    role_id_map: dict[int, int] = field(default_factory=dict)
    channel_id_map: dict[int, int] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)
    unsupported_channels: list[str] = field(default_factory=list)


class BackupFormatError(ValueError):
    pass


def _channel_kind(channel: discord.abc.GuildChannel) -> str | None:
    if isinstance(channel, discord.CategoryChannel):
        return "category"
    if isinstance(channel, discord.StageChannel):
        return "stage"
    if isinstance(channel, discord.VoiceChannel):
        return "voice"
    if isinstance(channel, discord.ForumChannel):
        return "media" if channel.is_media() else "forum"
    if isinstance(channel, discord.TextChannel):
        return "news" if channel.is_news() else "text"
    return None


def _serialize_overwrites(channel: discord.abc.GuildChannel) -> list[dict[str, Any]]:
    serialized: list[dict[str, Any]] = []
    for target, overwrite in channel.overwrites.items():
        allow, deny = overwrite.pair()
        serialized.append(
            {
                "target_type": "role" if isinstance(target, discord.Role) else "member",
                "target_id": target.id,
                "allow": allow.value,
                "deny": deny.value,
            }
        )
    return serialized


def _serialize_channel(channel: discord.abc.GuildChannel) -> dict[str, Any] | None:
    kind = _channel_kind(channel)
    if kind is None:
        return None

    category_id = getattr(channel, "category_id", None)
    saved: dict[str, Any] = {
        "id": channel.id,
        "name": channel.name,
        "type": kind,
        "position": channel.position,
        "category_id": category_id,
        "overwrites": _serialize_overwrites(channel),
    }

    for attribute in ("topic", "nsfw", "slowmode_delay"):
        if hasattr(channel, attribute):
            saved[attribute] = getattr(channel, attribute)

    if isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
        saved["default_auto_archive_duration"] = (
            channel.default_auto_archive_duration
        )
        saved["default_thread_slowmode_delay"] = (
            channel.default_thread_slowmode_delay
        )

    if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
        saved["bitrate"] = channel.bitrate
        saved["user_limit"] = channel.user_limit

    if isinstance(channel, discord.ForumChannel):
        saved["available_tags"] = [
            {
                "name": tag.name,
                "moderated": tag.moderated,
                "emoji": str(tag.emoji) if tag.emoji is not None else None,
            }
            for tag in channel.available_tags
        ]

    return saved


def make_server_backup_snapshot(guild: discord.Guild) -> dict[str, Any]:
    roles = [
        {
            "id": role.id,
            "name": role.name,
            "permissions": role.permissions.value,
            "colour": role.colour.value,
            "hoist": role.hoist,
            "mentionable": role.mentionable,
            "position": role.position,
        }
        for role in sorted(guild.roles, key=lambda item: item.position)
        if not role.is_default() and not role.managed
    ]

    supported_channels: list[dict[str, Any]] = []
    unsupported_channels: list[str] = []
    for channel in sorted(
        guild.channels,
        key=lambda item: (
            0 if isinstance(item, discord.CategoryChannel) else 1,
            item.position,
        ),
    ):
        serialized = _serialize_channel(channel)
        if serialized is None:
            unsupported_channels.append(channel.name)
        else:
            supported_channels.append(serialized)

    return {
        "version": BACKUP_VERSION,
        "guild_id": guild.id,
        "guild_name": guild.name,
        "roles": roles,
        "channels": supported_channels,
        "unsupported_channels": unsupported_channels,
    }


def _validate_snapshot(guild: discord.Guild, snapshot: Any) -> dict[str, Any]:
    if not isinstance(snapshot, dict) or snapshot.get("version") != BACKUP_VERSION:
        raise BackupFormatError("Das gespeicherte Backup hat ein ungültiges Format.")
    try:
        saved_guild_id = int(snapshot["guild_id"])
    except (KeyError, TypeError, ValueError) as error:
        raise BackupFormatError("Im Backup fehlt eine gültige Server-ID.") from error
    if saved_guild_id != guild.id:
        raise BackupFormatError(
            "Dieses Backup gehört zu einem anderen Discord-Server."
        )
    if not isinstance(snapshot.get("roles"), list) or not isinstance(
        snapshot.get("channels"), list
    ):
        raise BackupFormatError("Im Backup fehlen Rollen- oder Kanaldaten.")
    for key in ("roles", "channels"):
        if any(not isinstance(item, dict) for item in snapshot[key]):
            raise BackupFormatError("Das Backup enthält ungültige Einträge.")
    return snapshot


def _name_matches(name: str, saved_name: str) -> bool:
    return name.casefold() == saved_name.casefold()


def _role_candidates(guild: discord.Guild, saved_name: str) -> list[discord.Role]:
    return [
        role
        for role in guild.roles
        if not role.is_default()
        and not role.managed
        and _name_matches(role.name, saved_name)
    ]


def _channel_candidates(
    guild: discord.Guild,
    saved: dict[str, Any],
    parent: discord.CategoryChannel | None,
) -> list[discord.abc.GuildChannel]:
    expected_parent_id = parent.id if parent is not None else None
    return [
        channel
        for channel in guild.channels
        if _channel_kind(channel) == saved.get("type")
        and _name_matches(channel.name, str(saved.get("name", "")))
        and getattr(channel, "category_id", None) == expected_parent_id
    ]


def _restore_overwrites(
    guild: discord.Guild,
    records: Any,
    role_map: dict[int, discord.Role],
    report: BackupRestoreReport,
) -> dict[discord.Role | discord.Member | discord.Object, discord.PermissionOverwrite]:
    if not isinstance(records, list):
        report.failures.append("Ein Kanal enthält ungültige Berechtigungen.")
        return {}

    overwrites: dict[
        discord.Role | discord.Member | discord.Object,
        discord.PermissionOverwrite,
    ] = {}
    for record in records:
        try:
            target_id = int(record["target_id"])
            allow = discord.Permissions(int(record["allow"]))
            deny = discord.Permissions(int(record["deny"]))
            target_type = record["target_type"]
        except (KeyError, TypeError, ValueError):
            report.failures.append("Eine Kanalberechtigung war ungültig.")
            continue

        if target_type == "role":
            target = role_map.get(target_id) or guild.get_role(target_id)
        elif target_type == "member":
            target = discord.Object(id=target_id)
        else:
            target = None

        if target is None:
            report.failures.append(
                f"Berechtigung für Rolle {target_id} konnte nicht übernommen werden."
            )
            continue

        overwrites[target] = discord.PermissionOverwrite.from_pair(allow, deny)

    return overwrites


async def _create_channel(
    guild: discord.Guild,
    saved: dict[str, Any],
    parent: discord.CategoryChannel | None,
    overwrites: dict[
        discord.Role | discord.Member | discord.Object,
        discord.PermissionOverwrite,
    ],
) -> discord.abc.GuildChannel:
    kind = saved["type"]
    name = saved["name"]
    reason = "Restoring a saved server structure without deleting existing channels"

    if kind == "category":
        return await guild.create_category(
            name,
            overwrites=overwrites,
            reason=reason,
        )

    if kind in {"text", "news"}:
        return await guild.create_text_channel(
            name,
            category=parent,
            news=kind == "news",
            topic=saved.get("topic") or "",
            nsfw=bool(saved.get("nsfw", False)),
            slowmode_delay=int(saved.get("slowmode_delay", 0)),
            default_auto_archive_duration=int(
                saved.get("default_auto_archive_duration", 1440)
            ),
            default_thread_slowmode_delay=int(
                saved.get("default_thread_slowmode_delay", 0)
            ),
            overwrites=overwrites,
            reason=reason,
        )

    if kind in {"voice", "stage"}:
        creator = (
            guild.create_stage_channel
            if kind == "stage"
            else guild.create_voice_channel
        )
        return await creator(
            name,
            category=parent,
            bitrate=int(saved.get("bitrate", 64000)),
            user_limit=int(saved.get("user_limit", 0)),
            overwrites=overwrites,
            nsfw=bool(saved.get("nsfw", False)),
            reason=reason,
        )

    if kind in {"forum", "media"}:
        tags = [
            discord.ForumTag(
                name=str(tag["name"]),
                moderated=bool(tag.get("moderated", False)),
                emoji=tag.get("emoji"),
            )
            for tag in saved.get("available_tags", [])
            if isinstance(tag, dict) and tag.get("name")
        ]
        return await guild.create_forum(
            name,
            topic=saved.get("topic") or "",
            category=parent,
            slowmode_delay=int(saved.get("slowmode_delay", 0)),
            nsfw=bool(saved.get("nsfw", False)),
            media=kind == "media",
            overwrites=overwrites,
            default_auto_archive_duration=int(
                saved.get("default_auto_archive_duration", 1440)
            ),
            default_thread_slowmode_delay=int(
                saved.get("default_thread_slowmode_delay", 0)
            ),
            available_tags=tags,
            reason=reason,
        )

    raise BackupFormatError(f"Der Kanaltyp {kind!r} wird nicht unterstützt.")


async def restore_server_backup(
    guild: discord.Guild,
    snapshot: Any,
) -> BackupRestoreReport:
    snapshot = _validate_snapshot(guild, snapshot)
    report = BackupRestoreReport(
        unsupported_channels=[
            str(name) for name in snapshot.get("unsupported_channels", [])
        ]
    )
    role_map: dict[int, discord.Role] = {guild.id: guild.default_role}

    roles = sorted(snapshot["roles"], key=lambda item: int(item.get("position", 0)))
    for saved in roles:
        try:
            saved_id = int(saved["id"])
            name = str(saved["name"])
            permissions = discord.Permissions(int(saved["permissions"]))
            colour = discord.Colour(int(saved["colour"]))
        except (KeyError, TypeError, ValueError) as error:
            raise BackupFormatError("Eine Rollenangabe im Backup ist ungültig.") from error

        role = guild.get_role(saved_id)
        created = False
        if role is None:
            candidates = _role_candidates(guild, name)
            if len(candidates) == 1:
                role = candidates[0]
            elif len(candidates) > 1:
                report.failures.append(
                    f"Rolle {name!r} ist mehrfach vorhanden und blieb unverändert."
                )
                continue
            else:
                try:
                    role = await guild.create_role(
                        name=name,
                        permissions=permissions,
                        colour=colour,
                        hoist=bool(saved.get("hoist", False)),
                        mentionable=bool(saved.get("mentionable", False)),
                        reason="Restoring a saved server structure without deleting roles",
                    )
                    created = True
                except discord.HTTPException as error:
                    report.failures.append(f"Rolle {name!r}: {error}")
                    continue

        if created:
            report.roles_created += 1
        else:
            report.roles_existing += 1

        role_map[saved_id] = role
        report.role_id_map[saved_id] = role.id

    saved_channels = snapshot["channels"]
    categories = [
        channel for channel in saved_channels if channel.get("type") == "category"
    ]
    other_channels = [
        channel for channel in saved_channels if channel.get("type") != "category"
    ]
    channel_map: dict[int, discord.abc.GuildChannel] = {}

    for saved in categories:
        try:
            saved_id = int(saved["id"])
            name = str(saved["name"])
        except (KeyError, TypeError, ValueError) as error:
            raise BackupFormatError("Eine Kategorie im Backup ist ungültig.") from error

        channel = guild.get_channel(saved_id)
        created = False
        if not isinstance(channel, discord.CategoryChannel):
            candidates = [
                item
                for item in guild.categories
                if _name_matches(item.name, name)
            ]
            if len(candidates) == 1:
                channel = candidates[0]
            elif len(candidates) > 1:
                report.failures.append(
                    f"Kategorie {name!r} ist mehrfach vorhanden und blieb unverändert."
                )
                continue
            else:
                overwrites = _restore_overwrites(
                    guild, saved.get("overwrites", []), role_map, report
                )
                try:
                    channel = await guild.create_category(
                        name,
                        overwrites=overwrites,
                        reason="Restoring a saved server structure without deleting channels",
                    )
                    created = True
                except discord.HTTPException as error:
                    report.failures.append(f"Kategorie {name!r}: {error}")
                    continue

        if created:
            report.channels_created += 1
        else:
            report.channels_existing += 1

        channel_map[saved_id] = channel
        report.channel_id_map[saved_id] = channel.id

    for saved in sorted(other_channels, key=lambda item: int(item.get("position", 0))):
        try:
            saved_id = int(saved["id"])
            name = str(saved["name"])
            kind = str(saved["type"])
            saved_parent_id = saved.get("category_id")
            parent = (
                channel_map.get(int(saved_parent_id))
                if saved_parent_id is not None
                else None
            )
        except (KeyError, TypeError, ValueError) as error:
            raise BackupFormatError("Ein Kanal im Backup ist ungültig.") from error

        if saved_parent_id is not None and not isinstance(
            parent, discord.CategoryChannel
        ):
            report.failures.append(
                f"Kanal {name!r} wurde übersprungen, weil seine Kategorie fehlt."
            )
            continue

        channel = guild.get_channel(saved_id)
        created = False
        if channel is None or _channel_kind(channel) != kind:
            candidates = _channel_candidates(guild, saved, parent)
            if len(candidates) == 1:
                channel = candidates[0]
            elif len(candidates) > 1:
                report.failures.append(
                    f"Kanal {name!r} ist mehrfach vorhanden und blieb unverändert."
                )
                continue
            else:
                overwrites = _restore_overwrites(
                    guild, saved.get("overwrites", []), role_map, report
                )
                try:
                    channel = await _create_channel(
                        guild,
                        saved,
                        parent if isinstance(parent, discord.CategoryChannel) else None,
                        overwrites,
                    )
                    created = True
                except (discord.HTTPException, BackupFormatError) as error:
                    report.failures.append(f"Kanal {name!r}: {error}")
                    continue

        if created:
            report.channels_created += 1
        else:
            report.channels_existing += 1

        channel_map[saved_id] = channel
        report.channel_id_map[saved_id] = channel.id

    return report


# ---- Discord-Bot-Code ----

import asyncio
import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import discord
from discord.ext import commands


PREFIX = "$"
BOT_TOKEN_ENV = "DISCORD_BOT_TOKEN"
CONFIG_PATH = Path(__file__).with_name("bot_config.json")
PANEL_BANNER_PATH = Path(__file__).with_name("ticket-banner.png")
TICKET_TOPIC_PREFIX = "legacy-ticket"
TICKET_CATEGORY_NAME = "Tickets"
CLAIM_BUTTON_ID = "legacy-skins:ticket:claim"
CLOSE_BUTTON_ID = "legacy-skins:ticket:close"
PANEL_BUTTON_ID = "legacy-skins:ticket:open"
SUPPORT_PANEL_BUTTON_ID = "legacy-skins:support:open"
QUESTION_PANEL_BUTTON_ID = "legacy-skins:question:open"
IMAGE_MIME_EXTENSIONS = {
    "image/gif": ".gif",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
SUPPORTED_IMAGE_EXTENSIONS = set(IMAGE_MIME_EXTENSIONS.values()) | {".jpeg"}
LINK_TIMEOUT_DURATION = timedelta(minutes=30)
LINK_PATTERN = re.compile(
    r"(?i)(?:"
    r"\b(?:https?|ftp)://[^\s<>]+"
    r"|\bwww\d?\.[^\s<>]+"
    r"|(?<![@\w.-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})"
    r"(?::\d{1,5})?(?:/[^\s<>]*)?"
    r"|(?<![\w.-])(?:\d{1,3}\.){3}\d{1,3}"
    r"(?::\d{1,5})?(?:/[^\s<>]*)?"
    r")"
)

PANEL_DESCRIPTION = (
    "Um einen Kauf abzuwickeln, klicke auf **Ticket erstellen** und beantworte "
    "die drei Pflichtfragen. Danach wird ein privater Ticketkanal erstellt und "
    "das Support-Team benachrichtigt.\n\n"
    "**Das musst du angeben**\n"
    "• Welches Pack möchten sie kaufen?\n"
    "• Mit welcher Zahlungsmethode zahlen sie?\n"
    "• Auf welcher Plattform spielen sie?\n\n"
    "Bitte keine Passwörter oder Zugangsdaten angeben."
)
SUPPORT_PANEL_DESCRIPTION = (
    "Erklär uns dein Problem, damit wir dir weiterhelfen können.\n\n"
    "Klicke auf **Support-Ticket öffnen** und beschreibe dein Anliegen im "
    "Formular. Danach wird ein privater Ticketkanal erstellt und das Team "
    "benachrichtigt.\n\n"
    "Bitte keine Passwörter oder Zugangsdaten angeben."
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("legacy-skins-bot")


@dataclass(frozen=True)
class TicketMetadata:
    creator_id: int
    claimer_id: int | None = None
    closed: bool = False


def load_configuration() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {
            "owner_roles": {},
            "welcome_channels": {},
            "server_backups": {},
            "link_strikes": {},
        }

    try:
        loaded: Any = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"{CONFIG_PATH.name} is not valid JSON. Fix or remove the file."
        ) from error

    if not isinstance(loaded, dict):
        raise RuntimeError(f"{CONFIG_PATH.name} must contain a JSON object.")

    normalized: dict[str, Any] = {}
    for key in ("owner_roles", "welcome_channels"):
        entries = loaded.get(key, {})
        if not isinstance(entries, dict):
            raise RuntimeError(f"'{key}' in bot_config.json must be an object.")

        normalized_entries: dict[str, int] = {}
        for guild_id, configured_id in entries.items():
            try:
                normalized_entries[str(int(guild_id))] = int(configured_id)
            except (TypeError, ValueError) as error:
                raise RuntimeError(
                    f"Every {key} entry must contain numeric guild and target IDs."
                ) from error
        normalized[key] = normalized_entries

    server_backups = loaded.get("server_backups", {})
    if not isinstance(server_backups, dict):
        raise RuntimeError("'server_backups' in bot_config.json must be an object.")
    normalized_backups: dict[str, dict[str, Any]] = {}
    for guild_id, snapshot in server_backups.items():
        try:
            normalized_guild_id = str(int(guild_id))
        except (TypeError, ValueError) as error:
            raise RuntimeError(
                "Every server backup entry must have a numeric guild ID."
            ) from error
        if not isinstance(snapshot, dict):
            raise RuntimeError("Every server backup entry must be an object.")
        normalized_backups[normalized_guild_id] = snapshot
    normalized["server_backups"] = normalized_backups

    link_strikes = loaded.get("link_strikes", {})
    if not isinstance(link_strikes, dict):
        raise RuntimeError("'link_strikes' in bot_config.json must be an object.")
    normalized_link_strikes: dict[str, int] = {}
    for identifier, strike_count in link_strikes.items():
        try:
            guild_id_text, user_id_text = str(identifier).split(":", 1)
            guild_id = int(guild_id_text)
            user_id = int(user_id_text)
            count = int(strike_count)
        except (TypeError, ValueError) as error:
            raise RuntimeError(
                "Every link strike must use a 'guild ID:user ID' key and a "
                "numeric count."
            ) from error
        if guild_id <= 0 or user_id <= 0 or count <= 0:
            raise RuntimeError("Link strike IDs and counts must be positive.")
        normalized_link_strikes[f"{guild_id}:{user_id}"] = count
    normalized["link_strikes"] = normalized_link_strikes

    return normalized


def save_configuration(configuration: dict[str, Any]) -> None:
    temporary_path = CONFIG_PATH.with_suffix(".tmp")
    temporary_path.write_text(
        json.dumps(configuration, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    temporary_path.replace(CONFIG_PATH)


def copy_configuration(
    configuration: dict[str, Any],
) -> dict[str, Any]:
    return {key: dict(values) for key, values in configuration.items()}


def encode_ticket_topic(metadata: TicketMetadata) -> str:
    claimer_id = metadata.claimer_id or 0
    return (
        f"{TICKET_TOPIC_PREFIX}|creator={metadata.creator_id}"
        f"|claimer={claimer_id}|closed={int(metadata.closed)}"
    )


def parse_ticket_topic(topic: str | None) -> TicketMetadata | None:
    if not topic or not topic.startswith(f"{TICKET_TOPIC_PREFIX}|"):
        return None

    values: dict[str, str] = {}
    for section in topic.split("|")[1:]:
        key, separator, value = section.partition("=")
        if separator:
            values[key] = value

    try:
        creator_id = int(values["creator"])
        claimer_value = int(values.get("claimer", "0"))
        closed = values.get("closed", "0") == "1"
    except (KeyError, TypeError, ValueError):
        return None

    return TicketMetadata(
        creator_id=creator_id,
        claimer_id=claimer_value or None,
        closed=closed,
    )


def make_ticket_embed(
    requester: discord.Member,
    *,
    title: str,
    answers: list[tuple[str, str]],
) -> discord.Embed:
    embed = discord.Embed(
        title=title,
        description=(
            f"Ticket erstellt von {requester.mention}. "
            "Das Support-Team kann die Anfrage jetzt übernehmen."
        ),
        color=discord.Color.blurple(),
    )
    for question, answer in answers:
        embed.add_field(name=question, value=answer or "—", inline=False)
    embed.set_footer(text="Bitte keine Passwörter oder Zugangsdaten angeben.")
    return embed


def make_say_embed(text: str) -> discord.Embed:
    return discord.Embed(
        title="Legacy Skins",
        description=text,
        color=discord.Color.blurple(),
    )


def make_say_image_embeds(filenames: list[str]) -> list[discord.Embed]:
    embeds: list[discord.Embed] = []
    for filename in filenames:
        embed = discord.Embed(color=discord.Color.blurple())
        embed.set_image(url=f"attachment://{filename}")
        embeds.append(embed)
    return embeds


def make_welcome_embed(member: discord.Member) -> discord.Embed:
    guild = member.guild
    embed = discord.Embed(
        title=f"✨ Willkommen bei {guild.name}!",
        description=(
            f"Hallo {member.mention}, schön, dass du bei **Legacy Skins** "
            "dabei bist!\n\n"
            "Wir freuen uns, dich in unserer Community zu haben."
        ),
        color=discord.Color.from_rgb(244, 177, 45),
    )
    if guild.member_count is not None:
        member_count = f"{guild.member_count:,}".replace(",", ".")
        embed.add_field(
            name="Mitglied",
            value=f"Du bist Mitglied **#{member_count}**.",
            inline=True,
        )
    embed.add_field(
        name="Schön, dass du da bist",
        value="Schau dich in den Kanälen um und hab viel Spaß!",
        inline=True,
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.set_footer(text="Legacy Skins • Community")
    return embed


def image_extension_for(attachment: discord.Attachment) -> str | None:
    content_type = (attachment.content_type or "").split(";", 1)[0].lower()
    if content_type in IMAGE_MIME_EXTENSIONS:
        return IMAGE_MIME_EXTENSIONS[content_type]

    extension = Path(attachment.filename).suffix.lower()
    return extension if extension in SUPPORTED_IMAGE_EXTENSIONS else None


def contains_link(text: str) -> bool:
    return LINK_PATTERN.search(text) is not None


def staff_role_for(guild: discord.Guild, client: TicketBot) -> discord.Role | None:
    role_id = client.configuration["owner_roles"].get(str(guild.id))
    return guild.get_role(role_id) if role_id else None


def ticket_lock(channel_id: int) -> asyncio.Lock:
    lock = TICKET_LOCKS.get(channel_id)
    if lock is None:
        lock = asyncio.Lock()
        TICKET_LOCKS[channel_id] = lock
    return lock


def user_mentions(user_ids: list[int]) -> str:
    unique_ids = dict.fromkeys(user_ids)
    return " ".join(f"<@{user_id}>" for user_id in unique_ids)


def allowed_user_mentions(user_ids: list[int]) -> discord.AllowedMentions:
    unique_ids = dict.fromkeys(user_ids)
    return discord.AllowedMentions(
        users=[discord.Object(id=user_id) for user_id in unique_ids],
        roles=False,
        everyone=False,
    )


class TicketBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(command_prefix=PREFIX, intents=intents)
        self.configuration = load_configuration()

    async def setup_hook(self) -> None:
        self.add_view(TicketPanelView())
        self.add_view(SupportPanelView())
        self.add_view(TicketControls())


class TicketPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Ticket erstellen",
        style=discord.ButtonStyle.primary,
        custom_id=PANEL_BUTTON_ID,
    )
    async def open_ticket(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[TicketPanelView],
    ) -> None:
        await interaction.response.send_modal(TicketOrderModal())


class SupportPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Support",
        style=discord.ButtonStyle.danger,
        custom_id=SUPPORT_PANEL_BUTTON_ID,
        emoji="🎟️",
    )
    async def open_support_ticket(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[SupportPanelView],
    ) -> None:
        await interaction.response.send_modal(SupportRequestModal())

    @discord.ui.button(
        label="Frage",
        style=discord.ButtonStyle.primary,
        custom_id=QUESTION_PANEL_BUTTON_ID,
        emoji="❓",
    )
    async def open_question_ticket(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[SupportPanelView],
    ) -> None:
        await interaction.response.send_modal(QuestionRequestModal())


class TicketOrderModal(discord.ui.Modal):
    def __init__(self) -> None:
        super().__init__(title="Legacy Skins · Kaufanfrage")
        self.pack = discord.ui.TextInput(
            required=True,
            max_length=500,
        )
        self.payment_method = discord.ui.TextInput(
            required=True,
            max_length=500,
        )
        self.platform = discord.ui.TextInput(
            required=True,
            max_length=500,
        )
        self.add_item(
            discord.ui.Label(
                text="Welches Pack möchten sie kaufen?",
                component=self.pack,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Mit welcher Zahlungsmethode zahlen sie?",
                component=self.payment_method,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Auf welcher Plattform spielen sie?",
                component=self.platform,
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await submit_ticket_request(
            interaction,
            ticket_title="Legacy Skins · Kaufanfrage",
            channel_prefix="ticket",
            answers=[
                (
                    "Welches Pack möchten sie kaufen?",
                    str(self.pack.value).strip(),
                ),
                (
                    "Mit welcher Zahlungsmethode zahlen sie?",
                    str(self.payment_method.value).strip(),
                ),
                (
                    "Auf welcher Plattform spielen sie?",
                    str(self.platform.value).strip(),
                ),
            ],
        )


class SupportRequestModal(discord.ui.Modal):
    def __init__(self) -> None:
        super().__init__(title="Legacy Skins · Support")
        self.problem = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=1000,
        )
        self.add_item(
            discord.ui.Label(
                text="Beschreiben sie ihr Problem.",
                component=self.problem,
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await submit_ticket_request(
            interaction,
            ticket_title="Legacy Skins · Support",
            channel_prefix="support",
            answers=[
                (
                    "Beschreiben sie ihr Problem.",
                    str(self.problem.value).strip(),
                )
            ],
        )


class QuestionRequestModal(discord.ui.Modal):
    def __init__(self) -> None:
        super().__init__(title="Legacy Skins · Frage")
        self.question = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=1000,
        )
        self.add_item(
            discord.ui.Label(
                text="Welche frage hätten sie?",
                component=self.question,
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await submit_ticket_request(
            interaction,
            ticket_title="Legacy Skins · Frage",
            channel_prefix="frage",
            answers=[
                (
                    "Welche frage hätten sie?",
                    str(self.question.value).strip(),
                )
            ],
        )


class TicketControls(discord.ui.View):
    def __init__(self, claimed: bool = False) -> None:
        super().__init__(timeout=None)
        if claimed:
            for item in self.children:
                if getattr(item, "custom_id", None) == CLAIM_BUTTON_ID:
                    item.disabled = True

    @discord.ui.button(
        label="Claim",
        style=discord.ButtonStyle.success,
        custom_id=CLAIM_BUTTON_ID,
    )
    async def claim_ticket(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[TicketControls],
    ) -> None:
        if not isinstance(interaction.client, TicketBot):
            await interaction.response.send_message(
                "Der Bot konnte seine Konfiguration nicht laden.",
                ephemeral=True,
            )
            return

        channel = interaction.channel
        guild = interaction.guild
        if not isinstance(channel, discord.TextChannel) or guild is None:
            await interaction.response.send_message(
                "Dieser Knopf funktioniert nur in einem Ticketkanal.",
                ephemeral=True,
            )
            return

        role = staff_role_for(guild, interaction.client)
        member = interaction.user
        if role is None:
            await interaction.response.send_message(
                "Die Staff-Rolle ist nicht eingerichtet. Bitte ein Admin "
                "verwendet zuerst `$setownerrole <Rollen-ID>`.",
                ephemeral=True,
            )
            return
        if not isinstance(member, discord.Member) or role not in member.roles:
            await interaction.response.send_message(
                "Nur Mitglieder der konfigurierten Staff-Rolle können Tickets "
                "claimen.",
                ephemeral=True,
            )
            return

        async with ticket_lock(channel.id):
            metadata = parse_ticket_topic(channel.topic)
            if metadata is None:
                await interaction.response.send_message(
                    "Dieser Kanal ist kein Ticket des Bots.",
                    ephemeral=True,
                )
                return
            if metadata.closed:
                await interaction.response.send_message(
                    "Dieses Ticket wird bereits geschlossen.",
                    ephemeral=True,
                )
                return
            if metadata.claimer_id is not None:
                await interaction.response.edit_message(
                    view=TicketControls(claimed=True)
                )
                await interaction.followup.send(
                    f"Dieses Ticket wurde bereits von <@{metadata.claimer_id}> "
                    "geclaimt.",
                    ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return

            updated_metadata = TicketMetadata(
                creator_id=metadata.creator_id,
                claimer_id=member.id,
                closed=False,
            )
            await channel.edit(topic=encode_ticket_topic(updated_metadata))

        await interaction.response.edit_message(view=TicketControls(claimed=True))
        claim_embed = discord.Embed(
            title="Ticket übernommen",
            description=(
                f"Dieses Ticket wurde von {member.mention} geclaimt.\n"
                f"Ticket-Ersteller: <@{metadata.creator_id}>"
            ),
            color=discord.Color.green(),
        )
        await channel.send(
            content=user_mentions([member.id, metadata.creator_id]),
            embed=claim_embed,
            allowed_mentions=allowed_user_mentions(
                [member.id, metadata.creator_id]
            ),
        )

    @discord.ui.button(
        label="Schließen",
        style=discord.ButtonStyle.danger,
        custom_id=CLOSE_BUTTON_ID,
    )
    async def close_ticket(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[TicketControls],
    ) -> None:
        if not isinstance(interaction.client, TicketBot):
            await interaction.response.send_message(
                "Der Bot konnte seine Konfiguration nicht laden.",
                ephemeral=True,
            )
            return

        channel = interaction.channel
        guild = interaction.guild
        if not isinstance(channel, discord.TextChannel) or guild is None:
            await interaction.response.send_message(
                "Dieser Knopf funktioniert nur in einem Ticketkanal.",
                ephemeral=True,
            )
            return

        async with ticket_lock(channel.id):
            metadata = parse_ticket_topic(channel.topic)
            if metadata is None:
                await interaction.response.send_message(
                    "Dieser Kanal ist kein Ticket des Bots.",
                    ephemeral=True,
                )
                return
            if metadata.closed:
                await interaction.response.send_message(
                    "Dieses Ticket wird bereits geschlossen.",
                    ephemeral=True,
                )
                return

            member = interaction.user
            role = staff_role_for(guild, interaction.client)
            is_staff = (
                isinstance(member, discord.Member)
                and role is not None
                and role in member.roles
            )
            if not is_staff and member.id != metadata.creator_id:
                await interaction.response.send_message(
                    "Nur der Ticket-Ersteller oder die konfigurierte Staff-Rolle "
                    "kann dieses Ticket schließen.",
                    ephemeral=True,
                )
                return

            closed_metadata = TicketMetadata(
                creator_id=metadata.creator_id,
                claimer_id=metadata.claimer_id,
                closed=True,
            )
            await channel.edit(topic=encode_ticket_topic(closed_metadata))

        participants = [metadata.creator_id, member.id]
        if metadata.claimer_id is not None:
            participants.append(metadata.claimer_id)
        close_embed = discord.Embed(
            title="Ticket geschlossen",
            description=(
                f"Geschlossen von {member.mention}.\n"
                f"Ticket-Ersteller: <@{metadata.creator_id}>\n"
                + (
                    f"Geclaimt von: <@{metadata.claimer_id}>\n"
                    if metadata.claimer_id is not None
                    else "Dieses Ticket wurde nicht geclaimt.\n"
                )
                + "Dieser Kanal wird in 5 Sekunden gelöscht."
            ),
            color=discord.Color.red(),
        )
        await interaction.response.send_message(
            "Das Ticket wird in 5 Sekunden gelöscht.",
            ephemeral=True,
        )
        try:
            await channel.send(
                content=user_mentions(participants),
                embed=close_embed,
                allowed_mentions=allowed_user_mentions(participants),
            )
        except discord.HTTPException:
            logger.exception("Could not post the ticket closure embed.")

        await asyncio.sleep(5)
        try:
            await channel.delete(reason=f"Ticket geschlossen von {member}.")
        except discord.NotFound:
            pass
        except discord.HTTPException:
            logger.exception( **…**

_This response is too long to display in full._
