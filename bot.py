import discord
from discord.ext import commands
import os
import random
import datetime
import aiohttp
import json

intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="$", intents=intents, help_command=None)

CONFIG_FILE = os.path.join(os.path.dirname(__file__), "config.json")

def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r") as f:
            return json.load(f)
    return {}

def save_config(data):
    with open(CONFIG_FILE, "w") as f:
        json.dump(data, f, indent=2)


class FuhView(discord.ui.View):
    def __init__(self, target: discord.Member, role: discord.Role, invoker: discord.Member):
        super().__init__(timeout=300)
        self.target = target
        self.role = role
        self.invoker = invoker

    @discord.ui.button(label="Accept ✅", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.target.id:
            await interaction.response.send_message("This offer is not for you.", ephemeral=True)
            return
        try:
            await self.target.add_roles(self.role, reason="Accepted $fuh offer")
            for item in self.children:
                item.disabled = True
            embed = interaction.message.embeds[0]
            embed.color = 0x57F287
            embed.set_footer(text=f"✅ {self.target.display_name} accepted the offer.")
            await interaction.response.edit_message(embed=embed, view=self)

            # ── Notify staff chat ──────────────────────────────────────────
            config = load_config()
            staff_channel_id = config.get(str(interaction.guild.id), {}).get("staff_chat_id")
            if staff_channel_id:
                staff_ch = interaction.guild.get_channel(staff_channel_id)
                if staff_ch:
                    welcome = (
                        f"**Welcome {self.target.mention}!**\n\n"
                        f"If you want to make more/easier profit, buy middleman role in the appropriate channel.\n\n"
                        f"Please check your DM for a full guide on how to hit if you're still confused.\n\n"
                        f"For additional information, please read the staff guide or ask any available staff.\n\n"
                        f"**Good luck!**"
                    )
                    await staff_ch.send(welcome)
        except discord.Forbidden:
            await interaction.response.send_message("I don't have permission to assign that role.", ephemeral=True)

    @discord.ui.button(label="Reject ❌", style=discord.ButtonStyle.danger)
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.target.id:
            await interaction.response.send_message("This offer is not for you.", ephemeral=True)
            return
        for item in self.children:
            item.disabled = True
        embed = interaction.message.embeds[0]
        embed.color = 0xED4245
        embed.set_footer(text=f"❌ {self.target.display_name} rejected the offer.")
        await interaction.response.edit_message(embed=embed, view=self)

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True


# ── Ticket System Views ───────────────────────────────────────────────────────

class PanelView(discord.ui.View):
    """Persistent panel view — survives bot restarts."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="📩 Request Middleman",
        style=discord.ButtonStyle.primary,
        custom_id="panel:open_ticket"
    )
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        user = interaction.user

        config = load_config()
        guild_cfg = config.get(str(guild.id), {})
        mm_role_id = guild_cfg.get("mm_role_id")
        category_id = guild_cfg.get("ticket_category_id")

        mm_role = guild.get_role(mm_role_id) if mm_role_id else None
        category = guild.get_channel(category_id) if category_id else None

        # Check if user already has an open ticket
        existing = discord.utils.get(guild.text_channels, name=f"ticket-{user.name.lower()}")
        if existing:
            await interaction.response.send_message(
                f"You already have an open ticket: {existing.mention}", ephemeral=True
            )
            return

        # Build permission overwrites
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        }
        if mm_role:
            overwrites[mm_role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)

        try:
            channel = await guild.create_text_channel(
                name=f"ticket-{user.name.lower()}",
                category=category,
                overwrites=overwrites,
                reason=f"Middleman ticket opened by {user}"
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "I don't have permission to create channels. Make sure I have **Manage Channels**.", ephemeral=True
            )
            return

        # Build ticket embed
        embed = discord.Embed(
            title="🎫 Middleman Request",
            description=(
                f"Welcome {user.mention}! A middleman will be with you shortly.\n\n"
                "Please describe your trade while you wait:\n"
                "• What are you trading?\n"
                "• Who is the other party?\n\n"
                "Click **Close Ticket** when the trade is complete."
            ),
            color=0x5865F2
        )
        embed.set_footer(text=f"Ticket opened by {user.display_name}")

        ping_msg = mm_role.mention if mm_role else "*(no MM role set — use $setmmrole)*"
        await channel.send(content=f"{user.mention} {ping_msg}", embed=embed, view=TicketView())
        await interaction.response.send_message(f"✅ Your ticket has been created: {channel.mention}", ephemeral=True)


class TicketView(discord.ui.View):
    """Persistent ticket buttons — Claim and Close."""
    def __init__(self):
        super().__init__(timeout=None)

    def _has_mm_role(self, interaction: discord.Interaction) -> bool:
        config = load_config()
        role_id = config.get(str(interaction.guild.id), {}).get("mm_role_id")
        if not role_id:
            return False
        role = interaction.guild.get_role(role_id)
        return role in interaction.user.roles if role else False

    @discord.ui.button(
        label="🙋 Claim Ticket",
        style=discord.ButtonStyle.success,
        custom_id="ticket:claim"
    )
    async def claim_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._has_mm_role(interaction):
            await interaction.response.send_message(
                "Only middlemen can claim tickets.", ephemeral=True
            )
            return
        button.disabled = True
        button.label = f"✅ Claimed by {interaction.user.display_name}"
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(
            f"🙋 {interaction.user.mention} has claimed this ticket."
        )

    @discord.ui.button(
        label="🔒 Close Ticket",
        style=discord.ButtonStyle.danger,
        custom_id="ticket:close"
    )
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._has_mm_role(interaction):
            await interaction.response.send_message(
                "Only middlemen can close tickets.", ephemeral=True
            )
            return
        await interaction.response.send_message("🔒 Closing ticket in 3 seconds…")
        import asyncio
        await asyncio.sleep(3)
        try:
            await interaction.channel.delete(reason=f"Ticket closed by {interaction.user}")
        except discord.Forbidden:
            await interaction.followup.send("I don't have permission to delete this channel.")


@bot.event
async def on_ready():
    bot.add_view(PanelView())
    bot.add_view(TicketView())
    bot.add_view(MminfoView())
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    print(f"Prefix: $")
    print("------")


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        await ctx.send(f"Unknown command. Use `$help` to see available commands.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"Missing argument. Use `$help {ctx.command}` for usage.")
    elif isinstance(error, commands.BadArgument):
        await ctx.send(f"Invalid argument. Use `$help {ctx.command}` for usage.")
    elif isinstance(error, commands.MissingPermissions):
        await ctx.send("You don't have permission to use this command.")
    else:
        await ctx.send(f"An error occurred: {error}")


# ── Help ──────────────────────────────────────────────────────────────────────

@bot.command(name="help")
async def help_cmd(ctx, command_name: str = None):
    """Shows all commands or info about a specific command."""
    if command_name:
        cmd = bot.get_command(command_name)
        if not cmd:
            await ctx.send(f"No command named `{command_name}` found.")
            return
        embed = discord.Embed(
            title=f"${cmd.name}",
            description=cmd.help or "No description available.",
            color=0x5865F2
        )
        if cmd.aliases:
            embed.add_field(name="Aliases", value=", ".join(f"`${a}`" for a in cmd.aliases), inline=False)
        await ctx.send(embed=embed)
        return

    embed = discord.Embed(
        title="Bot Commands",
        description="All commands use the `$` prefix.",
        color=0x5865F2
    )
    categories = {
        "General": ["help", "ping", "info", "serverinfo", "avatar"],
        "Fun": ["roll", "flip", "8ball", "choose", "rps", "steal"],
        "Tickets": ["panel", "setmmrole", "setticketcategory", "add", "close"],
        "Recruitment": ["fuh", "setmercyrole", "mminfo", "temp", "fill", "setvouches", "vouches"],
        "Moderation": ["kick", "ban", "clear", "to", "uto", "warn", "warnings", "clearwarnings"],
        "Utility": ["poll", "remind", "calc", "say", "announce"],
    }
    for category, cmds in categories.items():
        lines = []
        for name in cmds:
            cmd = bot.get_command(name)
            if cmd:
                lines.append(f"`${cmd.name}` — {cmd.brief or cmd.help or '—'}")
        if lines:
            embed.add_field(name=category, value="\n".join(lines), inline=False)
    embed.set_footer(text="Use $help <command> for details.")
    await ctx.send(embed=embed)


# ── General ───────────────────────────────────────────────────────────────────

@bot.command(name="ping")
async def ping(ctx):
    """Shows the bot's latency."""
    latency = round(bot.latency * 1000)
    await ctx.send(f"🏓 Pong! Latency: **{latency}ms**")


@bot.command(name="info")
async def info(ctx):
    """Shows info about the bot."""
    embed = discord.Embed(title="Bot Info", color=0x5865F2)
    embed.add_field(name="Prefix", value="`$`", inline=True)
    embed.add_field(name="Servers", value=str(len(bot.guilds)), inline=True)
    embed.add_field(name="Latency", value=f"{round(bot.latency * 1000)}ms", inline=True)
    embed.set_thumbnail(url=bot.user.display_avatar.url)
    await ctx.send(embed=embed)


@bot.command(name="serverinfo")
async def serverinfo(ctx):
    """Shows info about the current server."""
    guild = ctx.guild
    embed = discord.Embed(title=guild.name, color=0x5865F2)
    embed.add_field(name="Owner", value=str(guild.owner), inline=True)
    embed.add_field(name="Members", value=str(guild.member_count), inline=True)
    embed.add_field(name="Channels", value=str(len(guild.channels)), inline=True)
    embed.add_field(name="Roles", value=str(len(guild.roles)), inline=True)
    embed.add_field(name="Created", value=guild.created_at.strftime("%b %d, %Y"), inline=True)
    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
    await ctx.send(embed=embed)


@bot.command(name="avatar")
async def avatar(ctx, member: discord.Member = None):
    """Shows a user's avatar. Usage: $avatar [@user]"""
    member = member or ctx.author
    embed = discord.Embed(title=f"{member.display_name}'s avatar", color=0x5865F2)
    embed.set_image(url=member.display_avatar.url)
    await ctx.send(embed=embed)


# ── Fun ───────────────────────────────────────────────────────────────────────

@bot.command(name="roll")
async def roll(ctx, dice: str = "1d6"):
    """Roll dice. Usage: $roll [NdN] (e.g. $roll 2d20)"""
    try:
        parts = dice.lower().split("d")
        if len(parts) != 2:
            raise ValueError
        num, sides = int(parts[0]), int(parts[1])
        if num < 1 or num > 100 or sides < 2 or sides > 1000:
            await ctx.send("Use between 1–100 dice with 2–1000 sides.")
            return
        rolls = [random.randint(1, sides) for _ in range(num)]
        total = sum(rolls)
        rolls_str = ", ".join(str(r) for r in rolls)
        if num == 1:
            await ctx.send(f"🎲 Rolled a **d{sides}**: **{total}**")
        else:
            await ctx.send(f"🎲 Rolled **{num}d{sides}**: [{rolls_str}] = **{total}**")
    except (ValueError, IndexError):
        await ctx.send("Invalid format. Try `$roll 2d6`.")


@bot.command(name="flip")
async def flip(ctx):
    """Flip a coin."""
    result = random.choice(["Heads", "Tails"])
    emoji = "🪙"
    await ctx.send(f"{emoji} **{result}!**")


@bot.command(name="8ball", aliases=["8b"])
async def eight_ball(ctx, *, question: str):
    """Ask the magic 8-ball a question. Usage: $8ball <question>"""
    responses = [
        "It is certain.", "It is decidedly so.", "Without a doubt.",
        "Yes, definitely.", "You may rely on it.", "As I see it, yes.",
        "Most likely.", "Outlook good.", "Yes.", "Signs point to yes.",
        "Reply hazy, try again.", "Ask again later.", "Better not tell you now.",
        "Cannot predict now.", "Concentrate and ask again.",
        "Don't count on it.", "My reply is no.", "My sources say no.",
        "Outlook not so good.", "Very doubtful.",
    ]
    answer = random.choice(responses)
    embed = discord.Embed(color=0x5865F2)
    embed.add_field(name="Question", value=question, inline=False)
    embed.add_field(name="🎱 Answer", value=answer, inline=False)
    await ctx.send(embed=embed)


@bot.command(name="choose")
async def choose(ctx, *, options: str):
    """Choose between options. Usage: $choose option1, option2, option3"""
    choices = [o.strip() for o in options.split(",") if o.strip()]
    if len(choices) < 2:
        await ctx.send("Give me at least 2 options separated by commas.")
        return
    picked = random.choice(choices)
    await ctx.send(f"🤔 I choose: **{picked}**")


@bot.command(name="rps")
async def rps(ctx, choice: str):
    """Play rock paper scissors. Usage: $rps <rock/paper/scissors>"""
    choice = choice.lower()
    options = ["rock", "paper", "scissors"]
    if choice not in options:
        await ctx.send("Choose `rock`, `paper`, or `scissors`.")
        return
    bot_choice = random.choice(options)
    emojis = {"rock": "🪨", "paper": "📄", "scissors": "✂️"}
    if choice == bot_choice:
        result = "It's a **tie**!"
    elif (choice == "rock" and bot_choice == "scissors") or \
         (choice == "paper" and bot_choice == "rock") or \
         (choice == "scissors" and bot_choice == "paper"):
        result = "You **win**! 🎉"
    else:
        result = "You **lose**! 😔"
    await ctx.send(
        f"{emojis[choice]} vs {emojis[bot_choice]} — {result}"
    )


# ── Emoji Steal ───────────────────────────────────────────────────────────────

@bot.command(name="steal")
@commands.has_permissions(manage_emojis=True)
async def steal(ctx, emoji: str, *, name: str = None):
    """Steal a custom emoji and add it to this server. Usage: $steal <emoji> [newname]"""
    import re

    match = re.match(r"<(a?):(\w+):(\d+)>", emoji)
    if not match:
        await ctx.send("That doesn't look like a custom emoji. Use it like: `$steal :emoji: newname`")
        return

    animated = match.group(1) == "a"
    emoji_name = name or match.group(2)
    emoji_id = match.group(3)
    ext = "gif" if animated else "png"
    url = f"https://cdn.discordapp.com/emojis/{emoji_id}.{ext}"

    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            if resp.status != 200:
                await ctx.send("Couldn't download that emoji.")
                return
            image_bytes = await resp.read()

    try:
        new_emoji = await ctx.guild.create_custom_emoji(
            name=emoji_name,
            image=image_bytes,
            reason=f"Stolen by {ctx.author}"
        )
        await ctx.send(f"✅ Added {new_emoji} as `:{new_emoji.name}:`")
    except discord.HTTPException as e:
        if "maximum" in str(e).lower():
            await ctx.send("This server has reached the maximum number of emojis.")
        else:
            await ctx.send(f"Failed to add emoji: {e}")
    except discord.Forbidden:
        await ctx.send("I don't have permission to manage emojis.")


# ── Utility ───────────────────────────────────────────────────────────────────

@bot.command(name="poll")
async def poll(ctx, *, question: str):
    """Create a yes/no poll. Usage: $poll <question>"""
    embed = discord.Embed(title="📊 Poll", description=question, color=0x5865F2)
    embed.set_footer(text=f"Poll by {ctx.author.display_name}")
    msg = await ctx.send(embed=embed)
    await msg.add_reaction("✅")
    await msg.add_reaction("❌")


@bot.command(name="remind")
async def remind(ctx, seconds: int, *, message: str):
    """Set a reminder. Usage: $remind <seconds> <message>"""
    if seconds < 1 or seconds > 3600:
        await ctx.send("Seconds must be between 1 and 3600.")
        return
    await ctx.send(f"⏰ I'll remind you in **{seconds}s**: *{message}*")
    import asyncio
    await asyncio.sleep(seconds)
    await ctx.send(f"⏰ {ctx.author.mention} Reminder: **{message}**")


@bot.command(name="calc")
async def calc(ctx, *, expression: str):
    """Evaluate a math expression. Usage: $calc 2 + 2"""
    allowed = set("0123456789+-*/()., ")
    if not all(c in allowed for c in expression):
        await ctx.send("Only basic math (+, -, *, /) is allowed.")
        return
    try:
        result = eval(expression, {"__builtins__": {}})
        await ctx.send(f"🧮 `{expression}` = **{result}**")
    except Exception:
        await ctx.send("Couldn't evaluate that expression.")


# ── Role check decorators ─────────────────────────────────────────────────────

def has_mm_role():
    """Check decorator — passes if the user has the configured MM role."""
    async def predicate(ctx):
        config = load_config()
        role_id = config.get(str(ctx.guild.id), {}).get("mm_role_id")
        if not role_id:
            await ctx.send("No middleman role configured. Use `$setmmrole` first.", delete_after=5)
            return False
        role = ctx.guild.get_role(role_id)
        if role and role in ctx.author.roles:
            return True
        await ctx.send("Only middlemen can use this command.", delete_after=5)
        return False
    return commands.check(predicate)


def has_owner_role():
    """Check decorator — passes if the user has the configured Owner role."""
    async def predicate(ctx):
        config = load_config()
        role_id = config.get(str(ctx.guild.id), {}).get("owner_role_id")
        if not role_id:
            await ctx.send("No owner role configured. Use `$setownerrole` first.", delete_after=5)
            return False
        role = ctx.guild.get_role(role_id)
        if role and role in ctx.author.roles:
            return True
        await ctx.send("❌ Only the owner can use this command.", delete_after=5)
        return False
    return commands.check(predicate)


# ── Ticket / Panel Setup ─────────────────────────────────────────────────────

@bot.command(name="setownerrole")
@commands.has_permissions(administrator=True)
async def setownerrole(ctx, role_id: int):
    """Set the owner role for restricted commands. Usage: $setownerrole <role_id>"""
    role = ctx.guild.get_role(role_id)
    if not role:
        await ctx.send(f"❌ No role found with ID `{role_id}`.")
        return
    config = load_config()
    config.setdefault(str(ctx.guild.id), {})["owner_role_id"] = role_id
    save_config(config)
    await ctx.send(f"✅ Owner role set to **{role.name}**.")


@bot.command(name="setmmrole")
@has_owner_role()
async def setmmrole(ctx, role_id: int):
    """Set the role pinged when a ticket is opened. Usage: $setmmrole <role_id>"""
    role = ctx.guild.get_role(role_id)
    if not role:
        await ctx.send(f"No role found with ID `{role_id}`.")
        return
    config = load_config()
    config.setdefault(str(ctx.guild.id), {})["mm_role_id"] = role_id
    save_config(config)
    await ctx.send(f"✅ Middleman role set to **{role.name}**.")


@bot.command(name="setticketcategory")
@has_owner_role()
async def setticketcategory(ctx, category_id: int):
    """Set the category where ticket channels are created. Usage: $setticketcategory <category_id>"""
    category = ctx.guild.get_channel(category_id)
    if not category or not isinstance(category, discord.CategoryChannel):
        await ctx.send(f"No category found with ID `{category_id}`. Right-click a category → Copy ID.")
        return
    config = load_config()
    config.setdefault(str(ctx.guild.id), {})["ticket_category_id"] = category_id
    save_config(config)
    await ctx.send(f"✅ Ticket category set to **{category.name}**.")


@bot.command(name="panel")
@has_owner_role()
async def panel(ctx):
    """Send the middleman request panel. Usage: $panel"""
    embed = discord.Embed(
        title="🎫 Middleman Service",
        description=(
            "Need a trusted middleman for your trade?\n\n"
            "Click the button below to open a private ticket. "
            "A middleman will join and assist you right away.\n\n"
            "**Our middlemen are:**\n"
            "✅ Verified and trusted\n"
            "✅ Available to assist fast\n"
            "✅ Here to protect both parties"
        ),
        color=0x5865F2
    )
    embed.set_footer(text="Only you and our team can see your ticket.")
    await ctx.send(embed=embed, view=PanelView())
    await ctx.message.delete()


@bot.command(name="add")
@has_mm_role()
async def add_user(ctx, member: discord.Member):
    """Add a trader to the current ticket. Usage: $add @user"""
    if not ctx.channel.name.startswith("ticket-"):
        await ctx.send("This command can only be used inside a ticket channel.", delete_after=5)
        return
    await ctx.channel.set_permissions(
        member,
        view_channel=True,
        send_messages=True,
        read_message_history=True
    )
    await ctx.send(f"✅ {member.mention} has been added to the ticket.")
    await ctx.message.delete()


@bot.command(name="close")
@has_mm_role()
async def close_ticket(ctx):
    """Close and delete the current ticket channel. Usage: $close"""
    if not ctx.channel.name.startswith("ticket-"):
        await ctx.send("This command can only be used inside a ticket channel.", delete_after=5)
        return
    await ctx.send("🔒 Ticket closed by a middleman. Deleting in 3 seconds…")
    import asyncio
    await asyncio.sleep(3)
    try:
        await ctx.channel.delete(reason=f"Ticket closed by {ctx.author}")
    except discord.Forbidden:
        await ctx.send("I don't have permission to delete this channel.")


# ── Middleman Info ────────────────────────────────────────────────────────────

MMINFO_TRANSLATIONS = {
    "en": {
        "title": "📜 Middleman Info",
        "desc": "A **Middleman (MM)** is a trusted staff member who makes trades safe.",
        "rules_name": "MM Rules",
        "rules_value": (
            "• Once a ticket is created, the MM who claims it must finish it.\n"
            "• After the trade finishes, you must vouch."
        ),
        "how_name": "🔧 How Does a MM Work?",
        "how_value": (
            "1️⃣ Seller gives item(s) to the MM.\n"
            "2️⃣ Buyer sends payment to seller.\n"
            "3️⃣ MM delivers to buyer."
        ),
    },
    "es": {
        "title": "📜 Información del Intermediario",
        "desc": "Un **Intermediario (MM)** es un miembro de confianza del equipo que hace que los intercambios sean seguros.",
        "rules_name": "Reglas del MM",
        "rules_value": (
            "• Una vez creado un ticket, el MM que lo reclame debe terminarlo.\n"
            "• Después del intercambio, debes dejar una valoración."
        ),
        "how_name": "🔧 ¿Cómo Funciona un MM?",
        "how_value": (
            "1️⃣ El vendedor entrega el/los artículo(s) al MM.\n"
            "2️⃣ El comprador envía el pago al vendedor.\n"
            "3️⃣ El MM entrega al comprador."
        ),
    },
    "de": {
        "title": "📜 Mittelsmann-Info",
        "desc": "Ein **Mittelsmann (MM)** ist ein vertrauenswürdiges Teammitglied, das Trades sicher macht.",
        "rules_name": "MM-Regeln",
        "rules_value": (
            "• Sobald ein Ticket erstellt wird, muss der MM, der es beansprucht, es abschließen.\n"
            "• Nach dem Trade musst du eine Bewertung hinterlassen."
        ),
        "how_name": "🔧 Wie Funktioniert ein MM?",
        "how_value": (
            "1️⃣ Verkäufer gibt Gegenstände an den MM.\n"
            "2️⃣ Käufer sendet Zahlung an den Verkäufer.\n"
            "3️⃣ MM liefert an den Käufer."
        ),
    },
    "pt": {
        "title": "📜 Informações do Intermediário",
        "desc": "Um **Intermediário (MM)** é um membro confiável da equipe que torna as trocas seguras.",
        "rules_name": "Regras do MM",
        "rules_value": (
            "• Assim que um ticket é criado, o MM que o reivindicar deve finalizá-lo.\n"
            "• Após a troca, você deve dar um vouch."
        ),
        "how_name": "🔧 Como Funciona um MM?",
        "how_value": (
            "1️⃣ Vendedor entrega o(s) item(s) ao MM.\n"
            "2️⃣ Comprador envia o pagamento ao vendedor.\n"
            "3️⃣ MM entrega ao comprador."
        ),
    },
    "fil": {
        "title": "📜 Impormasyon ng Middleman",
        "desc": "Ang **Middleman (MM)** ay isang pinagkakatiwalaang miyembro ng kawani na nagpapanatiling ligtas ang mga kalakalan.",
        "rules_name": "Mga Patakaran ng MM",
        "rules_value": (
            "• Kapag nalikha na ang ticket, dapat tapusin ng MM na nag-claim nito.\n"
            "• Pagkatapos ng kalakalan, kailangan mong mag-vouch."
        ),
        "how_name": "🔧 Paano Gumagana ang MM?",
        "how_value": (
            "1️⃣ Ibinibigay ng nagbebenta ang item(s) sa MM.\n"
            "2️⃣ Nagpadala ang bumibili ng bayad sa nagbebenta.\n"
            "3️⃣ Inihatid ng MM sa bumibili."
        ),
    },
}

def build_mminfo_embed(lang: str = "en") -> discord.Embed:
    t = MMINFO_TRANSLATIONS.get(lang, MMINFO_TRANSLATIONS["en"])
    embed = discord.Embed(title=t["title"], description=t["desc"], color=0x5865F2)
    embed.add_field(name=t["rules_name"], value=t["rules_value"], inline=False)
    embed.add_field(name=t["how_name"], value=t["how_value"], inline=False)
    embed.set_footer(text="LootBar Marketplace")
    return embed


class MminfoView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="I Understand", style=discord.ButtonStyle.success, custom_id="mminfo:understand", row=0)
    async def understand(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("✅ Great! You can open a ticket anytime you need a middleman.", ephemeral=True)

    @discord.ui.button(label="I Don't Understand", style=discord.ButtonStyle.danger, custom_id="mminfo:dontunderstand", row=0)
    async def dont_understand(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("❓ No worries! Feel free to ask a staff member and they'll explain everything to you.", ephemeral=True)

    @discord.ui.button(label="🇪🇸 Spanish", style=discord.ButtonStyle.secondary, custom_id="mminfo:es", row=1)
    async def spanish(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(embed=build_mminfo_embed("es"), ephemeral=True)

    @discord.ui.button(label="🇩🇪 German", style=discord.ButtonStyle.secondary, custom_id="mminfo:de", row=1)
    async def german(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(embed=build_mminfo_embed("de"), ephemeral=True)

    @discord.ui.button(label="🇵🇹 Portuguese", style=discord.ButtonStyle.secondary, custom_id="mminfo:pt", row=2)
    async def portuguese(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(embed=build_mminfo_embed("pt"), ephemeral=True)

    @discord.ui.button(label="🇵🇭 Filipino", style=discord.ButtonStyle.secondary, custom_id="mminfo:fil", row=2)
    async def filipino(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(embed=build_mminfo_embed("fil"), ephemeral=True)


@bot.command(name="mminfo")
async def mminfo(ctx):
    """Shows middleman info with language options. Usage: $mminfo"""
    await ctx.send(embed=build_mminfo_embed("en"), view=MminfoView())


# ── Fill Roles ────────────────────────────────────────────────────────────────

@bot.command(name="fill")
async def fill(ctx):
    """Fill all roles from Mercy Role up to your highest role. Usage: $fill"""
    member = ctx.author

    config = load_config()
    mercy_role_id = config.get(str(ctx.guild.id), {}).get("mercy_role_id")
    if not mercy_role_id:
        await ctx.send("No mercy role set. Use `$setmercyrole` first.")
        return

    mercy_role = ctx.guild.get_role(mercy_role_id)
    if not mercy_role:
        await ctx.send("The saved mercy role no longer exists. Please run `$setmercyrole` again.")
        return

    # Check caller has at least one role above mercy
    has_higher = any(r.position > mercy_role.position for r in member.roles if r != ctx.guild.default_role)
    if not has_higher:
        await ctx.send("❌ You need a role higher than the mercy role to use this command.")
        return

    # Find the user's current highest role (excluding @everyone)
    member_roles = [r for r in member.roles if r != ctx.guild.default_role]
    if not member_roles:
        await ctx.send(f"**{member.display_name}** has no roles to fill up to.")
        return

    highest = max(member_roles, key=lambda r: r.position)

    # Collect all server roles between mercy (exclusive) and highest (inclusive)
    # that the bot can assign and the user doesn't already have
    to_add = [
        r for r in ctx.guild.roles
        if mercy_role.position < r.position <= highest.position
        and r not in member.roles
        and r < ctx.guild.me.top_role
        and not r.managed
    ]

    if not to_add:
        await ctx.send(f"**{member.display_name}** already has all roles in that range.")
        return

    loading_embed = discord.Embed(
        title="🔄 Filling Roles",
        description=f"Filling **{len(to_add)}** missing role(s)...",
        color=0x5865F2
    )
    msg = await ctx.send(embed=loading_embed)

    await member.add_roles(*to_add, reason=f"$fill by {ctx.author}")

    done_embed = discord.Embed(
        title="✅ Roles Restored!",
        description=f"Added back **{len(to_add)}** role(s).",
        color=0x57F287
    )
    done_embed.add_field(
        name="Given",
        value=" ".join(r.mention for r in sorted(to_add, key=lambda r: r.position)),
        inline=False
    )
    await msg.edit(embed=done_embed)


# ── Promo ─────────────────────────────────────────────────────────────────────

@bot.command(name="promo")
@commands.has_permissions(administrator=True)
async def promo(ctx, member: discord.Member, role_id: int):
    """Give a user a role by ID. Usage: $promo @user <role_id>"""
    if member.bot:
        await ctx.send("❌ Cannot assign roles to a bot.")
        return
    role = ctx.guild.get_role(role_id)
    if not role:
        await ctx.send(f"❌ No role found with ID `{role_id}`. Double-check the role ID.")
        return
    if role >= ctx.guild.me.top_role:
        await ctx.send(f"❌ I can't assign **{role.name}** — it's higher than or equal to my top role.")
        return
    if role in member.roles:
        await ctx.send(f"{member.mention} already has the **{role.name}** role.")
        return

    await member.add_roles(role, reason=f"$promo by {ctx.author}")
    embed = discord.Embed(
        title="🎉 Role Assigned!",
        description=f"{member.mention} has been given {role.mention}.",
        color=role.color if role.color.value else 0x5865F2
    )
    await ctx.send(embed=embed)


@bot.command(name="transferrole")
@commands.has_permissions(administrator=True)
async def transferrole(ctx, member: discord.Member):
    """Transfer all your roles (except mercy) to another user. Usage: $transferrole @user"""
    if member.bot:
        await ctx.send("❌ Cannot transfer roles to a bot.")
        return
    if member == ctx.author:
        await ctx.send("❌ You can't transfer roles to yourself.")
        return

    config = load_config()
    mercy_role_id = config.get(str(ctx.guild.id), {}).get("mercy_role_id")

    roles_to_transfer = [
        r for r in ctx.author.roles
        if r != ctx.guild.default_role
        and (mercy_role_id is None or r.id != mercy_role_id)
        and r < ctx.guild.me.top_role
        and not r.managed
    ]

    if not roles_to_transfer:
        await ctx.send("❌ You have no transferable roles.")
        return

    to_add = [r for r in roles_to_transfer if r not in member.roles]
    to_remove = roles_to_transfer

    if to_add:
        await member.add_roles(*to_add, reason=f"$transferrole from {ctx.author}")
    await ctx.author.remove_roles(*to_remove, reason=f"$transferrole to {member}")

    embed = discord.Embed(
        title="🔄 Roles Transferred!",
        description=f"All roles from {ctx.author.mention} have been moved to {member.mention}.",
        color=0x5865F2
    )
    embed.add_field(
        name=f"Transferred ({len(to_remove)})",
        value=" ".join(r.mention for r in to_remove) or "none",
        inline=False
    )
    await ctx.send(embed=embed)


@bot.command(name="demote")
@commands.has_permissions(administrator=True)
async def demote(ctx, member: discord.Member, role_id: int):
    """Remove a role from a user by ID. Usage: $demote @user <role_id>"""
    if member.bot:
        await ctx.send("❌ Cannot remove roles from a bot.")
        return
    role = ctx.guild.get_role(role_id)
    if not role:
        await ctx.send(f"❌ No role found with ID `{role_id}`. Double-check the role ID.")
        return
    if role >= ctx.guild.me.top_role:
        await ctx.send(f"❌ I can't remove **{role.name}** — it's higher than or equal to my top role.")
        return
    if role not in member.roles:
        await ctx.send(f"{member.mention} doesn't have the **{role.name}** role.")
        return

    await member.remove_roles(role, reason=f"$demote by {ctx.author}")
    embed = discord.Embed(
        title="🔻 Role Removed!",
        description=f"{member.mention} has had {role.mention} removed.",
        color=0xED4245
    )
    await ctx.send(embed=embed)


# ── Mercy / Fuh ───────────────────────────────────────────────────────────────

@bot.command(name="setstaffchat")
@has_owner_role()
async def setstaffchat(ctx, channel_id: int):
    """Set the staff chat channel for welcome messages. Usage: $setstaffchat <channel_id>"""
    channel = ctx.guild.get_channel(channel_id)
    if not channel or not isinstance(channel, discord.TextChannel):
        await ctx.send(f"❌ No text channel found with ID `{channel_id}`.")
        return
    config = load_config()
    config.setdefault(str(ctx.guild.id), {})["staff_chat_id"] = channel_id
    save_config(config)
    await ctx.send(f"✅ Staff chat set to {channel.mention}. Welcome messages will be sent there when someone accepts a mercy offer.")


@bot.command(name="setmercyrole")
@has_owner_role()
async def setmercyrole(ctx, role_id: int):
    """Set the role assigned when a user accepts $fuh. Usage: $setmercyrole <role_id>"""
    role = ctx.guild.get_role(role_id)
    if not role:
        await ctx.send(f"No role found with ID `{role_id}`. Make sure you copy the correct role ID.")
        return
    config = load_config()
    config.setdefault(str(ctx.guild.id), {})["mercy_role_id"] = role_id
    save_config(config)
    await ctx.send(f"✅ Mercy role set to **{role.name}**.")


@bot.command(name="temp")
async def temp(ctx):
    """Toggle temp-strip on yourself. Usage: $temp"""
    member = ctx.author

    config = load_config()
    guild_cfg = config.setdefault(str(ctx.guild.id), {})
    mercy_role_id = guild_cfg.get("mercy_role_id")
    mercy_role = ctx.guild.get_role(mercy_role_id) if mercy_role_id else None

    saved_key = f"temp_roles_{member.id}"
    saved_ids = guild_cfg.get(saved_key)

    if saved_ids is None:
        # ── First call: strip all roles, keep mercy ────────────────────────
        roles_to_remove = [
            r for r in member.roles
            if r != ctx.guild.default_role
            and (mercy_role is None or r.id != mercy_role.id)
            and r < ctx.guild.me.top_role
        ]
        guild_cfg[saved_key] = [r.id for r in roles_to_remove]
        save_config(config)

        if roles_to_remove:
            await member.remove_roles(*roles_to_remove, reason=f"$temp by {ctx.author}")
        if mercy_role and mercy_role not in member.roles:
            await member.add_roles(mercy_role, reason="$temp — mercy role applied")

        embed = discord.Embed(
            title="🔒 Roles Stripped!",
            description=f"Removed **{len(roles_to_remove)}** role(s) from {member.mention}.",
            color=0xED4245
        )
        if roles_to_remove:
            embed.add_field(
                name="Removed",
                value=" ".join(r.mention for r in roles_to_remove),
                inline=False
            )
        if mercy_role:
            embed.add_field(name="Kept", value=mercy_role.mention, inline=False)
        await ctx.send(embed=embed)
    else:
        # ── Second call: restore saved roles ──────────────────────────────
        roles_to_restore = [
            ctx.guild.get_role(rid) for rid in saved_ids
            if ctx.guild.get_role(rid) and ctx.guild.get_role(rid) < ctx.guild.me.top_role
        ]
        roles_to_restore = [r for r in roles_to_restore if r]

        if roles_to_restore:
            await member.add_roles(*roles_to_restore, reason=f"$temp restore by {ctx.author}")

        del guild_cfg[saved_key]
        save_config(config)

        embed = discord.Embed(
            title="✅ Roles Restored!",
            description=f"Added back **{len(roles_to_restore)}** role(s) to {member.mention}.",
            color=0x57F287
        )
        if roles_to_restore:
            embed.add_field(
                name="Restored",
                value=" ".join(r.mention for r in roles_to_restore),
                inline=False
            )
        await ctx.send(embed=embed)


@bot.command(name="fuh")
@commands.has_permissions(administrator=True)
async def fuh(ctx, target: discord.Member):
    """Send a recruitment offer to a user. Usage: $fuh @user"""
    if target.bot:
        await ctx.send("You can't send an offer to a bot.")
        return

    config = load_config()
    guild_config = config.get(str(ctx.guild.id), {})
    role_id = guild_config.get("mercy_role_id")
    if not role_id:
        await ctx.send("No mercy role set. Use `$setmercyrole <role_id>` first.")
        return

    role = ctx.guild.get_role(role_id)
    if not role:
        await ctx.send("The saved mercy role no longer exists. Please run `$setmercyrole` again.")
        return

    embed = discord.Embed(
        title="⚠️ You've Been Scammed",
        description=(
            f"Hey {target.mention},\n\n"
            "It looks like you've been scammed. But don't worry — it doesn't have to end there.\n\n"
            "**Join us and turn it around.** Our team knows how to make real profit and we want you on board. "
            "You'll get access, support, and a chance to make more than you lost.\n\n"
            "Do you want in?"
        ),
        color=0xFEE75C
    )
    embed.set_footer(text="This offer expires in 5 minutes.")

    view = FuhView(target=target, role=role, invoker=ctx.author)
    await ctx.send(embed=embed, view=view)


# ── Vouches ───────────────────────────────────────────────────────────────────

@bot.command(name="setvouches")
@has_mm_role()
async def setvouches(ctx, member: discord.Member, amount: int):
    """Set a user's vouch count (1–5000). MM role only. Usage: $setvouches @user <number>"""
    if member.bot:
        await ctx.send("Cannot set vouches for a bot.")
        return
    if not 1 <= amount <= 5000:
        await ctx.send("Vouch count must be between **1** and **5000**.")
        return
    config = load_config()
    guild_cfg = config.setdefault(str(ctx.guild.id), {})
    vouches = guild_cfg.setdefault("vouches", {})
    vouches[str(member.id)] = amount
    save_config(config)
    await ctx.send(f"✅ Set **{member.display_name}**'s vouches to **{amount}**.")


@bot.command(name="vouches")
async def vouches(ctx, member: discord.Member = None):
    """Check a user's vouch count. Usage: $vouches [@user]"""
    member = member or ctx.author
    config = load_config()
    count = config.get(str(ctx.guild.id), {}).get("vouches", {}).get(str(member.id), 0)
    embed = discord.Embed(color=0x5865F2)
    embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
    embed.add_field(name="⭐ Vouches", value=str(count))
    await ctx.send(embed=embed)


# ── Moderation ────────────────────────────────────────────────────────────────

@bot.command(name="kick")
@commands.has_permissions(kick_members=True)
async def kick(ctx, member: discord.Member, *, reason: str = "No reason provided"):
    """Kick a member. Usage: $kick @user [reason]"""
    await member.kick(reason=reason)
    await ctx.send(f"👢 **{member}** was kicked. Reason: {reason}")


@bot.command(name="ban")
@commands.has_permissions(ban_members=True)
async def ban(ctx, member: discord.Member, *, reason: str = "No reason provided"):
    """Ban a member. Usage: $ban @user [reason]"""
    if member == ctx.author:
        await ctx.send("You can't ban yourself.")
        return
    if member.top_role >= ctx.guild.me.top_role:
        await ctx.send("I can't ban someone with a higher or equal role than me.")
        return
    try:
        await member.ban(reason=f"{reason} (by {ctx.author})")
        embed = discord.Embed(title="🔨 Member Banned", color=0xED4245)
        embed.add_field(name="User", value=str(member), inline=True)
        embed.add_field(name="Banned by", value=ctx.author.mention, inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        await ctx.send(embed=embed)
    except discord.Forbidden:
        await ctx.send("I don't have permission to ban that member.")


@bot.command(name="clear")
@commands.has_permissions(manage_messages=True)
async def clear(ctx, amount: int = 5):
    """Delete messages. Usage: $clear [amount] (default: 5, max: 100)"""
    amount = min(max(amount, 1), 100)
    deleted = await ctx.channel.purge(limit=amount + 1)
    msg = await ctx.send(f"🗑️ Deleted **{len(deleted) - 1}** messages.")
    import asyncio
    await asyncio.sleep(3)
    await msg.delete()


@bot.command(name="to")
@has_mm_role()
async def timeout_user(ctx, member: discord.Member, duration: str):
    """Timeout a user. Usage: $to @user <5min|30min|1h|10h|1d|10d|28d>"""
    durations = {
        "5min":  datetime.timedelta(minutes=5),
        "30min": datetime.timedelta(minutes=30),
        "1h":    datetime.timedelta(hours=1),
        "10h":   datetime.timedelta(hours=10),
        "1d":    datetime.timedelta(days=1),
        "10d":   datetime.timedelta(days=10),
        "28d":   datetime.timedelta(days=28),
    }
    delta = durations.get(duration.lower())
    if not delta:
        opts = ", ".join(f"`{k}`" for k in durations)
        await ctx.send(f"Invalid duration. Choose from: {opts}")
        return
    if member.bot:
        await ctx.send("Cannot timeout a bot.")
        return
    if member == ctx.author:
        await ctx.send("You can't timeout yourself.")
        return
    try:
        until = discord.utils.utcnow() + delta
        await member.timeout(until, reason=f"Timed out by {ctx.author}")
        await ctx.send(f"🔇 **{member.display_name}** has been timed out for **{duration}**.")
    except discord.Forbidden:
        await ctx.send("I don't have permission to timeout that member.")
    except discord.HTTPException as e:
        await ctx.send(f"Failed to timeout: {e}")


@bot.command(name="warn")
@has_mm_role()
async def warn(ctx, member: discord.Member, *, reason: str):
    """Warn a user and log it. Usage: $warn @user <reason>"""
    if member.bot:
        await ctx.send("Cannot warn a bot.")
        return
    config = load_config()
    guild_cfg = config.setdefault(str(ctx.guild.id), {})
    user_warns = guild_cfg.setdefault("warnings", {}).setdefault(str(member.id), [])
    entry = {
        "reason": reason,
        "by": str(ctx.author.id),
        "at": discord.utils.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    }
    user_warns.append(entry)
    save_config(config)
    count = len(user_warns)
    embed = discord.Embed(
        title="⚠️ Warning Issued",
        color=0xFEE75C
    )
    embed.add_field(name="User", value=member.mention, inline=True)
    embed.add_field(name="Warned by", value=ctx.author.mention, inline=True)
    embed.add_field(name="Total Warnings", value=str(count), inline=True)
    embed.add_field(name="Reason", value=reason, inline=False)
    await ctx.send(embed=embed)


@bot.command(name="warnings")
@has_mm_role()
async def warnings(ctx, member: discord.Member):
    """View a user's warning history. Usage: $warnings @user"""
    config = load_config()
    user_warns = config.get(str(ctx.guild.id), {}).get("warnings", {}).get(str(member.id), [])
    if not user_warns:
        await ctx.send(f"**{member.display_name}** has no warnings.")
        return
    embed = discord.Embed(
        title=f"⚠️ Warnings — {member.display_name}",
        color=0xFEE75C
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    for i, w in enumerate(user_warns, 1):
        by = ctx.guild.get_member(int(w["by"]))
        by_name = by.display_name if by else f"ID:{w['by']}"
        embed.add_field(
            name=f"#{i} — {w['at']}",
            value=f"**Reason:** {w['reason']}\n**By:** {by_name}",
            inline=False
        )
    embed.set_footer(text=f"{len(user_warns)} warning(s) total")
    await ctx.send(embed=embed)


@bot.command(name="clearwarnings")
@has_mm_role()
async def clearwarnings(ctx, member: discord.Member):
    """Clear all warnings for a user. Usage: $clearwarnings @user"""
    config = load_config()
    guild_cfg = config.get(str(ctx.guild.id), {})
    warns = guild_cfg.get("warnings", {})
    if str(member.id) not in warns or not warns[str(member.id)]:
        await ctx.send(f"**{member.display_name}** has no warnings to clear.")
        return
    warns[str(member.id)] = []
    save_config(config)
    await ctx.send(f"✅ Cleared all warnings for **{member.display_name}**.")


@bot.command(name="uto")
@has_mm_role()
async def untimeout_user(ctx, member: discord.Member):
    """Remove a timeout from a user. Usage: $uto @user"""
    if not member.is_timed_out():
        await ctx.send(f"**{member.display_name}** is not currently timed out.")
        return
    try:
        await member.timeout(None, reason=f"Timeout removed by {ctx.author}")
        await ctx.send(f"🔊 **{member.display_name}**'s timeout has been removed.")
    except discord.Forbidden:
        await ctx.send("I don't have permission to remove that timeout.")
    except discord.HTTPException as e:
        await ctx.send(f"Failed to remove timeout: {e}")


@bot.command(name="say")
@has_owner_role()
async def say(ctx, *, message: str):
    """Make the bot send a message. Usage: $say <message>"""
    await ctx.message.delete()
    await ctx.send(message)


@bot.command(name="announce")
@has_owner_role()
async def announce(ctx, *, message: str):
    """Send an announcement embed with @everyone. Usage: $announce <message>"""
    await ctx.message.delete()
    embed = discord.Embed(
        title="📢 Announcement",
        description=message,
        color=0xFEE75C
    )
    embed.set_footer(text=f"Announced by {ctx.author.display_name}")
    embed.timestamp = discord.utils.utcnow()
    await ctx.send("@everyone", embed=embed)


# ── Backup / Restore ──────────────────────────────────────────────────────────

@bot.command(name="setbackup")
@has_owner_role()
async def setbackup(ctx):
    """Save a snapshot of all current channels. Usage: $setbackup"""
    guild = ctx.guild
    snapshot = {"categories": [], "channels": []}

    # Save categories
    for cat in sorted(guild.categories, key=lambda c: c.position):
        overwrites = {}
        for target, overwrite in cat.overwrites.items():
            allow, deny = overwrite.pair()
            overwrites[str(target.id)] = {
                "type": "role" if isinstance(target, discord.Role) else "member",
                "allow": allow.value,
                "deny": deny.value
            }
        snapshot["categories"].append({
            "id": cat.id,
            "name": cat.name,
            "position": cat.position,
            "overwrites": overwrites
        })

    # Save channels (text, voice, stage, forum)
    for ch in sorted(guild.channels, key=lambda c: c.position):
        if isinstance(ch, discord.CategoryChannel):
            continue
        overwrites = {}
        for target, overwrite in ch.overwrites.items():
            allow, deny = overwrite.pair()
            overwrites[str(target.id)] = {
                "type": "role" if isinstance(target, discord.Role) else "member",
                "allow": allow.value,
                "deny": deny.value
            }
        entry = {
            "id": ch.id,
            "name": ch.name,
            "type": str(ch.type),
            "position": ch.position,
            "category_id": ch.category_id,
            "overwrites": overwrites
        }
        if isinstance(ch, discord.TextChannel):
            entry["topic"] = ch.topic or ""
            entry["nsfw"] = ch.is_nsfw()
            entry["slowmode_delay"] = ch.slowmode_delay
        elif isinstance(ch, discord.VoiceChannel):
            entry["bitrate"] = ch.bitrate
            entry["user_limit"] = ch.user_limit
        snapshot["channels"].append(entry)

    config = load_config()
    config.setdefault(str(guild.id), {})["channel_backup"] = snapshot
    save_config(config)

    embed = discord.Embed(
        title="💾 Backup Saved!",
        description=(
            f"Saved **{len(snapshot['categories'])}** categories and "
            f"**{len(snapshot['channels'])}** channels."
        ),
        color=0x57F287
    )
    embed.set_footer(text="Use $backup to restore this snapshot.")
    await ctx.send(embed=embed)


@bot.command(name="backup")
@has_owner_role()
async def backup(ctx):
    """Delete all channels and restore from the saved backup. Usage: $backup"""
    guild = ctx.guild
    config = load_config()
    snapshot = config.get(str(guild.id), {}).get("channel_backup")

    if not snapshot:
        await ctx.send("❌ No backup found. Run `$setbackup` first.")
        return

    await ctx.send("⚠️ Restoring backup — all channels will be deleted and rebuilt...")

    # ── Step 1: Recreate categories ────────────────────────────────────────────
    new_categories: dict[int, discord.CategoryChannel] = {}
    for cat_data in sorted(snapshot["categories"], key=lambda c: c["position"]):
        overwrites = {}
        for target_id, ow_data in cat_data["overwrites"].items():
            if ow_data["type"] == "role":
                target = guild.get_role(int(target_id))
            else:
                target = guild.get_member(int(target_id))
            if target:
                overwrites[target] = discord.PermissionOverwrite.from_pair(
                    discord.Permissions(ow_data["allow"]),
                    discord.Permissions(ow_data["deny"])
                )
        new_cat = await guild.create_category(
            name=cat_data["name"],
            overwrites=overwrites,
            reason="$backup restore"
        )
        new_categories[cat_data["id"]] = new_cat

    # ── Step 2: Recreate channels ──────────────────────────────────────────────
    new_channels: list[discord.abc.GuildChannel] = []
    restore_channel: discord.TextChannel | None = None

    for ch_data in sorted(snapshot["channels"], key=lambda c: c["position"]):
        overwrites = {}
        for target_id, ow_data in ch_data["overwrites"].items():
            if ow_data["type"] == "role":
                target = guild.get_role(int(target_id))
            else:
                target = guild.get_member(int(target_id))
            if target:
                overwrites[target] = discord.PermissionOverwrite.from_pair(
                    discord.Permissions(ow_data["allow"]),
                    discord.Permissions(ow_data["deny"])
                )

        category = new_categories.get(ch_data.get("category_id"))
        ch_type = ch_data["type"]

        try:
            if ch_type == "text":
                new_ch = await guild.create_text_channel(
                    name=ch_data["name"],
                    overwrites=overwrites,
                    category=category,
                    topic=ch_data.get("topic") or None,
                    nsfw=ch_data.get("nsfw", False),
                    slowmode_delay=ch_data.get("slowmode_delay", 0),
                    reason="$backup restore"
                )
                new_channels.append(new_ch)
                if restore_channel is None:
                    restore_channel = new_ch
            elif ch_type == "voice":
                new_ch = await guild.create_voice_channel(
                    name=ch_data["name"],
                    overwrites=overwrites,
                    category=category,
                    bitrate=min(ch_data.get("bitrate", 64000), guild.bitrate_limit),
                    user_limit=ch_data.get("user_limit", 0),
                    reason="$backup restore"
                )
                new_channels.append(new_ch)
        except discord.HTTPException:
            pass

    # ── Step 3: Delete old channels ────────────────────────────────────────────
    for ch in list(guild.channels):
        if ch in new_channels or ch in new_categories.values():
            continue
        try:
            await ch.delete(reason="$backup restore — clearing old channels")
        except discord.HTTPException:
            pass

    # ── Step 4: Send completion message ────────────────────────────────────────
    target_ch = restore_channel or ctx.channel
    embed = discord.Embed(
        title="✅ Backup Restored!",
        description=(
            f"Recreated **{len(new_categories)}** categories and "
            f"**{len(new_channels)}** channels from the saved backup."
        ),
        color=0x57F287
    )
    try:
        await target_ch.send(embed=embed)
    except discord.HTTPException:
        pass


token = os.environ.get("DISCORD_TOKEN")
if not token:
    raise RuntimeError("DISCORD_TOKEN environment variable is not set.")

bot.run(token)
