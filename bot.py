import os
import sys
import logging
import asyncio
import socket
import time
from collections import defaultdict, deque
from pathlib import Path
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv
import yt_dlp
import imageio_ffmpeg

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
if not TOKEN or TOKEN == "PASTE_YOUR_NEW_BOT_TOKEN_HERE":
    raise RuntimeError(
        "DISCORD_TOKEN is missing. Put your NEW bot token in the .env file (see .env.example)."
    )

VOICE_CHANNEL_ID_RAW = os.getenv("VOICE_CHANNEL_ID", "").strip()
VOICE_CHANNEL_ID = int(VOICE_CHANNEL_ID_RAW) if VOICE_CHANNEL_ID_RAW else None

WELCOME_CHANNEL_ID_RAW = os.getenv("WELCOME_CHANNEL_ID", "").strip()
WELCOME_CHANNEL_ID = int(WELCOME_CHANNEL_ID_RAW) if WELCOME_CHANNEL_ID_RAW else None

AUTO_ROLE_NAME = os.getenv("AUTO_ROLE_NAME", "? ??????").strip()

# Anti-spam settings
ANTI_SPAM_ENABLED = os.getenv("ANTI_SPAM_ENABLED", "1").strip() == "1"
SPAM_MAX_MESSAGES = int(os.getenv("SPAM_MAX_MESSAGES", "6"))          # messages allowed per window
SPAM_WINDOW_SECONDS = int(os.getenv("SPAM_WINDOW_SECONDS", "7"))      # flood window
SPAM_DUPLICATE_MESSAGES = int(os.getenv("SPAM_DUPLICATE_MESSAGES", "4"))
SPAM_MENTION_LIMIT = int(os.getenv("SPAM_MENTION_LIMIT", "6"))        # mentions in one message
SPAM_TIMEOUT_SECONDS = int(os.getenv("SPAM_TIMEOUT_SECONDS", "300"))  # 5 minutes
SPAM_ACTION_COOLDOWN_SECONDS = int(os.getenv("SPAM_ACTION_COOLDOWN_SECONDS", "30"))


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("bot")

# Prevent multiple instances (common cause of join/leave loops).
_instance_lock_socket = None

def acquire_single_instance_lock() -> None:
    global _instance_lock_socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 47831))
        s.listen(1)
    except OSError:
        log.error("Another bot instance is already running (port lock busy). Exiting.")
        sys.exit(0)
    _instance_lock_socket = s  # keep alive for process lifetime

intents = discord.Intents.default()
# Privileged intents: enable in Discord Developer Portal first, then set env vars to "1"
intents.members = os.getenv("ENABLE_MEMBERS_INTENT", "0").strip() == "1"  # for welcome/autorole on join
intents.message_content = os.getenv("ENABLE_MESSAGE_CONTENT_INTENT", "0").strip() == "1"  # for m!p prefix command

bot = commands.Bot(command_prefix=["!", "m!"], intents=intents)
_voice_connect_lock = asyncio.Lock()
bot.owner_ids_set = set()

FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()
YTDL_OPTS = {
    "format": "bestaudio[acodec!=none]/bestaudio/best",
    "noplaylist": True,
    "quiet": True,
    "no_warnings": True,
    "default_search": "ytsearch1",
    "source_address": "0.0.0.0",
}
FFMPEG_BEFORE_OPTS = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -nostdin"
FFMPEG_OPTS = "-vn"


async def get_owner_ids(client: discord.Client) -> set[int]:
    cached = getattr(client, "owner_ids_set", set())
    if cached:
        return cached
    app = await client.application_info()
    if app.team:
        owner_ids = {m.id for m in app.team.members}
    else:
        owner_ids = {app.owner.id}
    client.owner_ids_set = owner_ids
    return owner_ids


def owner_only():
    async def predicate(interaction: discord.Interaction) -> bool:
        owner_ids = await get_owner_ids(interaction.client)
        return interaction.user.id in owner_ids
    return app_commands.check(predicate)


async def _get_target_voice_channel():
    if not VOICE_CHANNEL_ID:
        return None
    channel = bot.get_channel(VOICE_CHANNEL_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(VOICE_CHANNEL_ID)
        except Exception as e:
            log.warning("Could not fetch voice channel %s: %s", VOICE_CHANNEL_ID, e)
            return None
    if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
        log.error("Channel %s is not a voice/stage channel (type=%s)", VOICE_CHANNEL_ID, type(channel))
        return None
    return channel


async def ensure_voice_connection(force: bool = False):
    """Connect to the configured voice channel and keep the connection alive."""
    if not VOICE_CHANNEL_ID:
        return
    if _voice_connect_lock.locked() and not force:
        return

    async with _voice_connect_lock:
        channel = await _get_target_voice_channel()
        if channel is None:
            return

        # Don't interrupt active music playback (e.g. user used m!p in another channel)
        for vc in bot.voice_clients:
            if vc.guild.id == channel.guild.id and (vc.is_playing() or vc.is_paused()):
                return

        # Already connected to the right channel
        for vc in bot.voice_clients:
            if vc.guild.id == channel.guild.id and vc.channel and vc.channel.id == channel.id:
                if vc.is_connected():
                    return
                # stale/broken voice client on right channel
                try:
                    await vc.disconnect(force=True)
                except Exception:
                    pass
                await asyncio.sleep(1)

        # Disconnect stale/wrong connection in same guild only
        for vc in list(bot.voice_clients):
            if vc.guild.id == channel.guild.id:
                try:
                    await vc.disconnect(force=True)
                except Exception:
                    pass
        if bot.voice_clients:
            await asyncio.sleep(1)

        try:
            log.info("Connecting to voice channel: %s (%s)", getattr(channel, "name", "?"), channel.id)
            vc = await channel.connect(timeout=30, reconnect=True, self_deaf=True, self_mute=False)
            # For stage channels, try to request to speak / unsuppress (best effort)
            if isinstance(channel, discord.StageChannel):
                try:
                    await channel.guild.change_voice_state(channel=channel, self_mute=False, self_deaf=True)
                    # Some stage setups need speak request; ignore failures.
                    if hasattr(vc, "request_to_speak"):
                        await vc.request_to_speak()
                except Exception:
                    pass
            log.info("Connected to voice channel: %s (%s)", channel.name, channel.id)
        except Exception as e:
            log.warning("Failed to connect to voice channel %s: %s", VOICE_CHANNEL_ID, e)


async def resolve_audio_source(query: str) -> tuple[str, str]:
    """Resolve a URL/search query to a playable stream URL and title."""
    def _extract():
        with yt_dlp.YoutubeDL(YTDL_OPTS) as ydl:
            info = ydl.extract_info(query, download=False)
            if "entries" in info:
                entries = [e for e in info["entries"] if e]
                if not entries:
                    raise ValueError("No results found.")
                info = entries[0]
            url = info.get("url")
            title = info.get("title") or "Unknown title"
            if not url:
                raise ValueError("Could not extract audio URL.")
            return url, title

    return await asyncio.to_thread(_extract)


def build_welcome_embed(member: discord.Member) -> discord.Embed:
    guild = member.guild
    count = guild.member_count or 0
    embed = discord.Embed(
        title="Welcome To ???????????? ???? ??",
        description=(
            f"?? Welcome {member.mention}\n\n"
            f"? Our Community Now Has **{count}** Members\n"
            f"? Enjoy Your Stay With Us & Have Fun ??."
        ),
        color=discord.Color.from_rgb(255, 255, 255),
        timestamp=datetime.now(timezone.utc),
    )
    embed.set_image(
        url="https://media.discordapp.net/attachments/1462058133835747381/1541202136480874516/standard.gif?ex=6b19cc57&is=6b187ad7&hm=3c8a9b10a9518e9e18979383e76025ee3c9892e04e9becac7989839599e6c9cd"
    )
    embed.set_footer(text="Copyright ????????????? ???? 2026 | @KAZOKA ??")
    return embed


@tasks.loop(seconds=60)
async def keep_voice_alive():
    try:
        await ensure_voice_connection()
    except Exception as e:
        log.warning("keep_voice_alive error: %s", e)


@keep_voice_alive.before_loop
async def before_keep_voice_alive():
    await bot.wait_until_ready()
    await asyncio.sleep(2)


@bot.event
async def on_ready():
    user = bot.user
    log.info("Logged in as %s (id=%s)", user, user.id if user else "unknown")
    try:
        await bot.change_presence(status=discord.Status.online, activity=discord.Activity(type=discord.ActivityType.listening, name="m!p"))
    except Exception:
        pass
    # Sync slash commands as guild commands only (avoids global+guild duplicates)
    try:
        app = await bot.application_info()
        # Remove global command copies to prevent duplicates in Discord UI
        try:
            await bot.http.bulk_upsert_global_commands(app.id, [])
            log.info("Cleared global app commands (to prevent duplicates)")
        except Exception as ge:
            log.warning("Failed to clear global app commands: %s", ge)

        for guild in bot.guilds:
            try:
                bot.tree.copy_global_to(guild=guild)
                guild_synced = await bot.tree.sync(guild=guild)
                log.info("Synced %d guild app command(s) to %s (%s)", len(guild_synced), guild.name, guild.id)
            except Exception as ge:
                log.warning("Failed to sync guild commands for %s: %s", guild.id, ge)
    except Exception as e:
        log.warning("Failed to sync app commands: %s", e)

    if VOICE_CHANNEL_ID:
        log.info("Configured voice channel ID: %s", VOICE_CHANNEL_ID)
        if not keep_voice_alive.is_running():
            keep_voice_alive.start()
        asyncio.create_task(ensure_voice_connection())
    else:
        log.warning("VOICE_CHANNEL_ID is not set. Bot will not auto-join a voice channel.")


@bot.event
async def on_voice_state_update(member, before, after):
    # If the bot itself was disconnected/moved, re-check (debounced by lock).
    if not bot.user or member.id != bot.user.id:
        return
    if not VOICE_CHANNEL_ID:
        return

    # If playing music, don't fight with the music session.
    guild = member.guild
    vc = guild.voice_client if guild else None
    if vc and (vc.is_playing() or vc.is_paused()):
        return

    # Moved to the target channel and connected -> nothing to do
    if after.channel and after.channel.id == VOICE_CHANNEL_ID:
        return

    # Disconnected or moved away -> reconnect
    await asyncio.sleep(3)
    await ensure_voice_connection()


@bot.event
async def on_member_join(member: discord.Member):
    """Give the configured role and send a welcome message when a member joins."""
    # Auto role
    if AUTO_ROLE_NAME:
        role = discord.utils.get(member.guild.roles, name=AUTO_ROLE_NAME)
        if role is None:
            role = discord.utils.find(lambda r: r.name.lower() == AUTO_ROLE_NAME.lower(), member.guild.roles)
        if role is None:
            log.warning("Auto-role not found: %r (guild=%s)", AUTO_ROLE_NAME, member.guild.name)
        elif role not in member.roles:
            try:
                await member.add_roles(role, reason="Auto role on join")
                log.info("Gave role %r to %s (%s) in %s", role.name, member, member.id, member.guild.name)
            except discord.Forbidden:
                log.error("Missing permissions to add role %r to %s in %s (check role hierarchy/admin)", role.name, member, member.guild.name)
            except Exception as e:
                log.error("Failed to add role %r to %s: %s", role.name, member, e)

    # Welcome message (embed)
    if WELCOME_CHANNEL_ID:
        channel = member.guild.get_channel(WELCOME_CHANNEL_ID)
        if channel is None:
            try:
                channel = await bot.fetch_channel(WELCOME_CHANNEL_ID)
            except Exception:
                channel = None
        if channel is not None and isinstance(channel, (discord.TextChannel, discord.Thread)):
            try:
                embed = build_welcome_embed(member)
                await channel.send(content=member.mention, embed=embed)
                log.info("Sent welcome embed for %s (%s) in #%s", member, member.id, getattr(channel, "name", channel.id))
            except Exception as e:
                log.warning("Failed to send welcome message for %s: %s", member, e)
        else:
            log.warning("Welcome channel not found or not a text channel: %s", WELCOME_CHANNEL_ID)


@bot.command(name="ping")
async def ping(ctx: commands.Context):
    await ctx.send(f"Pong! {round(bot.latency * 1000)}ms")


@bot.command(name="joinvoice")
@commands.has_permissions(administrator=True)
async def joinvoice(ctx: commands.Context):
    """Manually trigger a reconnect attempt to the configured voice channel."""
    await ensure_voice_connection(force=True)
    await ctx.send("Join attempt done. Check bot logs if it didn't connect.")


async def _play_query_in_guild(guild: discord.Guild, user: discord.abc.User, query: str):
    """Join user's voice channel and play a query. Returns (ok, message)."""
    voice_state = getattr(user, "voice", None)
    user_channel = getattr(voice_state, "channel", None)
    if user_channel is None:
        return False, "You must be in a voice channel first."

    vc = guild.voice_client
    try:
        if vc and vc.is_connected():
            if vc.channel and vc.channel.id != user_channel.id:
                await vc.move_to(user_channel)
        else:
            vc = await user_channel.connect(timeout=30, reconnect=True, self_deaf=True)
    except Exception as e:
        log.warning("Music join failed: %s", e)
        return False, "I couldn't join your voice channel (check permissions)."

    try:
        stream_url, title = await resolve_audio_source(query.strip())
    except Exception as e:
        log.warning("Music resolve failed for %r: %s", query, e)
        return False, "I couldn't find/play that track."

    def _after_play(err):
        if err:
            log.warning("Playback error: %s", err)
        # After music ends, return to the configured 24/7 voice channel (if set)
        if VOICE_CHANNEL_ID:
            fut = asyncio.run_coroutine_threadsafe(ensure_voice_connection(force=True), bot.loop)
            try:
                fut.result(timeout=15)
            except Exception:
                pass

    try:
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        source = discord.FFmpegPCMAudio(
            stream_url,
            executable=FFMPEG_EXE,
            before_options=FFMPEG_BEFORE_OPTS,
            options=FFMPEG_OPTS,
        )
        vc.play(source, after=_after_play)
    except Exception as e:
        log.exception("Music play failed: %s", e)
        return False, "I failed to start playback."

    return True, f"▶️ Now playing: **{title}**"


@bot.command(name="p")
async def play_music(ctx: commands.Context, *, query: str = ""):
    """Play a song by name or URL in the user's voice channel (usage: m!p <name/url>)."""
    if not query.strip():
        await ctx.reply("Usage: `m!p <song name or URL>`")
        return
    if not ctx.guild:
        await ctx.reply("This command can only be used in a server.")
        return
    async with ctx.typing():
        ok, msg = await _play_query_in_guild(ctx.guild, ctx.author, query)
    await ctx.reply(msg)


@bot.tree.command(name="clear", description="Delete messages from this channel (bot owner only)")
@app_commands.describe(
    amount="Number of messages to delete (1-100)",
    member="Only delete messages from this member (optional)",
)
@owner_only()
@app_commands.checks.bot_has_permissions(manage_messages=True, read_message_history=True)
@app_commands.guild_only()
async def slash_clear(
    interaction: discord.Interaction,
    amount: app_commands.Range[int, 1, 100],
    member: discord.Member | None = None,
):
    channel = interaction.channel
    if interaction.guild is None or channel is None or not hasattr(channel, "purge"):
        await interaction.response.send_message("This command can only be used in a server text channel.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True, thinking=True)

    def _check(m: discord.Message) -> bool:
        return member is None or m.author.id == member.id

    try:
        deleted = await channel.purge(
            limit=amount,
            check=_check,
            reason=f"Cleared by {interaction.user} ({interaction.user.id})",
        )
        msg = f"? Deleted {len(deleted)} message(s)."
        if member:
            msg += f" (from {member.mention})"
        await interaction.followup.send(msg, ephemeral=True)
    except discord.Forbidden:
        await interaction.followup.send("I couldn't delete messages (missing permissions / role hierarchy).", ephemeral=True)
    except discord.HTTPException as e:
        await interaction.followup.send(f"Failed to delete some messages ({e}). Messages older than 14 days may not be bulk-deletable.", ephemeral=True)


@bot.tree.command(name="ban", description="Ban a member (bot owner only)")
@app_commands.describe(member="Member to ban", reason="Reason for ban")
@owner_only()
@app_commands.guild_only()
async def slash_ban(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("This command can only be used in a server.", ephemeral=True)
        return

    # Permission checks
    bot_member = guild.me
    if not interaction.app_permissions.ban_members:
        await interaction.response.send_message("I don't have permission to ban members.", ephemeral=True)
        return
    if bot_member is None:
        await interaction.response.send_message("Bot member not found in this guild.", ephemeral=True)
        return
    if member.id == interaction.user.id:
        await interaction.response.send_message("You can't ban yourself.", ephemeral=True)
        return
    if guild.owner_id == member.id:
        await interaction.response.send_message("You can't ban the server owner.", ephemeral=True)
        return
    if member.top_role >= bot_member.top_role and guild.owner_id != bot_member.id:
        await interaction.response.send_message("I can't ban this member because their role is higher/equal to mine.", ephemeral=True)
        return

    try:
        await member.ban(reason=f"{reason} | Banned by {interaction.user} ({interaction.user.id})", delete_message_days=0)
        await interaction.response.send_message(f"✅ Banned **{member}**. Reason: {reason}", ephemeral=True)
    except discord.Forbidden:
        await interaction.response.send_message("I couldn't ban that member (missing permissions / role hierarchy).", ephemeral=True)
    except Exception:
        log.exception("Slash ban failed")
        if interaction.response.is_done():
            await interaction.followup.send("An error occurred while trying to ban.", ephemeral=True)
        else:
            await interaction.response.send_message("An error occurred while trying to ban.", ephemeral=True)


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        perms = ", ".join(error.missing_permissions) if error.missing_permissions else "required permissions"
        msg = f"You don't have permission to use this command ({perms})."
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return
    if isinstance(error, app_commands.BotMissingPermissions):
        perms = ", ".join(error.missing_permissions) if error.missing_permissions else "required permissions"
        msg = f"I don't have the required permissions ({perms})."
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return
    if isinstance(error, app_commands.CheckFailure):
        msg = "You don't have permission to use this command."
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return
    log.exception("App command error: %s", error)
    msg = "An error occurred."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except Exception:
        pass


# -------------------- Anti-spam --------------------
_user_msg_times: dict[tuple[int, int], deque[float]] = defaultdict(lambda: deque(maxlen=30))
_user_msg_hashes: dict[tuple[int, int], deque[tuple[float, str]]] = defaultdict(lambda: deque(maxlen=20))
_last_spam_action: dict[tuple[int, int], float] = {}


def _is_spam_immune(member: discord.Member) -> bool:
    perms = member.guild_permissions
    return (
        member.id == member.guild.owner_id
        or perms.administrator
        or perms.manage_guild
        or perms.manage_messages
        or perms.moderate_members
    )


async def _punish_spam(message: discord.Message, reason: str) -> None:
    guild = message.guild
    author = message.author
    if guild is None or not isinstance(author, discord.Member):
        return

    key = (guild.id, author.id)
    now = time.time()
    if now - _last_spam_action.get(key, 0) < SPAM_ACTION_COOLDOWN_SECONDS:
        return
    _last_spam_action[key] = now

    # Delete recent messages from this user in the channel (best effort)
    try:
        def _check(m: discord.Message) -> bool:
            return m.author.id == author.id
        await message.channel.purge(
            limit=20,
            check=_check,
            after=datetime.now(timezone.utc) - timedelta(seconds=max(SPAM_WINDOW_SECONDS, 30)),
        )
    except Exception:
        try:
            await message.delete()
        except Exception:
            pass

    # Timeout the member (requires Moderate Members permission)
    timed_out = False
    try:
        until = discord.utils.utcnow() + timedelta(seconds=SPAM_TIMEOUT_SECONDS)
        await author.timeout(until, reason=f"Anti-spam: {reason}")
        timed_out = True
    except Exception as e:
        log.warning("Anti-spam timeout failed for %s in %s: %s", author, guild.name, e)

    if timed_out:
        try:
            await message.channel.send(
                f"{author.mention} ?? ?????? ?????? ???? ?????? ({reason}).",
                delete_after=10,
            )
        except Exception:
            pass
        log.info("Anti-spam action: member=%s (%s) guild=%s reason=%s", author, author.id, guild.id, reason)


@bot.event
async def on_message(message: discord.Message):
    # Ignore DMs and bot messages
    if not message.guild or message.author.bot:
        if message.guild:
            await bot.process_commands(message)
        return

    if ANTI_SPAM_ENABLED and isinstance(message.author, discord.Member):
        member = message.author
        if not _is_spam_immune(member):
            key = (message.guild.id, member.id)
            now = time.time()

            # Mention spam / everyone ping abuse
            mention_count = len(message.mentions) + len(message.role_mentions)
            if message.mention_everyone:
                mention_count = max(mention_count, SPAM_MENTION_LIMIT)
            if mention_count >= SPAM_MENTION_LIMIT:
                await _punish_spam(message, "mention spam")
                return

            # Flood spam
            times = _user_msg_times[key]
            times.append(now)
            while times and now - times[0] > SPAM_WINDOW_SECONDS:
                times.popleft()
            if len(times) >= SPAM_MAX_MESSAGES:
                await _punish_spam(message, "message flood")
                return

            # Duplicate message spam (works when message content is available)
            content = (message.content or "").strip().lower()
            if content:
                hashes = _user_msg_hashes[key]
                while hashes and now - hashes[0][0] > SPAM_WINDOW_SECONDS:
                    hashes.popleft()
                same_count = sum(1 for _, h in hashes if h == content)
                hashes.append((now, content))
                if same_count + 1 >= SPAM_DUPLICATE_MESSAGES:
                    await _punish_spam(message, "duplicate messages")
                    return

    await bot.process_commands(message)


if __name__ == "__main__":
    acquire_single_instance_lock()
    bot.run(TOKEN, reconnect=True)
