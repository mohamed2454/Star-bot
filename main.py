import asyncio
import io
import os
import random
import sqlite3
import time

import discord
from discord.ext import commands
from PIL import Image, ImageDraw


def load_env(path: str = ".env"):
    """بيقرأ ملف .env ويحط القيم في البيئة (من غير مكتبات إضافية)"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), path)
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()
os.chdir(os.path.dirname(os.path.abspath(__file__)))

PREFIX = "--"
COLOR = 0x8A2BE2  # بنفسجي
WELCOME_IMAGE = os.getenv("WELCOME_IMAGE", "")  # رابط صورة الترحيب
XP_COOLDOWN = 60  # ثانية بين كل مرة تتحسب فيها XP

# ---------------- قاعدة البيانات ----------------
db = sqlite3.connect("bot.db")
db.execute(
    "CREATE TABLE IF NOT EXISTS settings("
    "guild_id INTEGER PRIMARY KEY, welcome_channel INTEGER, "
    "ticket_category INTEGER, support_role INTEGER)"
)
db.execute(
    "CREATE TABLE IF NOT EXISTS levels("
    "guild_id INTEGER, user_id INTEGER, xp INTEGER DEFAULT 0, "
    "level INTEGER DEFAULT 0, PRIMARY KEY(guild_id, user_id))"
)
db.commit()

SETTING_COLS = {"welcome_channel", "ticket_category", "support_role"}


def get_setting(guild_id: int, col: str):
    assert col in SETTING_COLS
    row = db.execute(f"SELECT {col} FROM settings WHERE guild_id=?", (guild_id,)).fetchone()
    return row[0] if row else None


def set_setting(guild_id: int, col: str, value: int):
    assert col in SETTING_COLS
    db.execute("INSERT OR IGNORE INTO settings(guild_id) VALUES(?)", (guild_id,))
    db.execute(f"UPDATE settings SET {col}=? WHERE guild_id=?", (value, guild_id))
    db.commit()


def xp_needed(level: int) -> int:
    return 5 * level**2 + 50 * level + 100


# ---------------- التكتات ----------------
class TicketPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="فتح تذكرة", emoji="🎫", style=discord.ButtonStyle.primary, custom_id="ticket:open")
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, user = interaction.guild, interaction.user

        # منع فتح أكتر من تذكرة
        for ch in guild.text_channels:
            if ch.topic == f"ticket:{user.id}":
                return await interaction.response.send_message(f"عندك تذكرة مفتوحة: {ch.mention}", ephemeral=True)

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        }
        role_id = get_setting(guild.id, "support_role")
        support = guild.get_role(role_id) if role_id else None
        if support:
            overwrites[support] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        cat_id = get_setting(guild.id, "ticket_category")
        category = guild.get_channel(cat_id) if cat_id else None

        channel = await guild.create_text_channel(
            name=f"ticket-{user.name}",
            category=category,
            topic=f"ticket:{user.id}",
            overwrites=overwrites,
        )
        embed = discord.Embed(
            title="🎫 تذكرة جديدة",
            description=f"أهلاً {user.mention}، اكتب مشكلتك وهيرد عليك الدعم قريب.",
            color=COLOR,
        )
        await channel.send(
            content=support.mention if support else None,
            embed=embed,
            view=TicketControls(),
        )
        await interaction.response.send_message(f"تم فتح تذكرتك: {channel.mention}", ephemeral=True)


class TicketControls(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="قفل التذكرة", emoji="🔒", style=discord.ButtonStyle.danger, custom_id="ticket:close")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = interaction.channel
        role_id = get_setting(interaction.guild.id, "support_role")
        is_support = role_id and interaction.guild.get_role(role_id) in interaction.user.roles
        is_owner = channel.topic == f"ticket:{interaction.user.id}"
        if not (is_owner or is_support or interaction.user.guild_permissions.manage_channels):
            return await interaction.response.send_message("مش مسموحلك تقفل التذكرة دي.", ephemeral=True)
        await interaction.response.send_message("🔒 هيتم حذف التذكرة بعد 5 ثواني...")
        import asyncio
        await asyncio.sleep(5)
        await channel.delete(reason=f"Ticket closed by {interaction.user}")


# ---------------- البوت ----------------
intents = discord.Intents.default()
intents.members = True
intents.message_content = True


class Bot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=PREFIX, intents=intents, help_command=None)
        self.xp_cooldowns: dict[tuple[int, int], float] = {}

    async def setup_hook(self):
        self.add_view(TicketPanel())
        self.add_view(TicketControls())
        await self.tree.sync()


bot = Bot()


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}")


# ---------------- الترحيب ----------------
AVATAR_CENTER = (1173, 383)  # مكان دايرة "صورة العضو" في البانر
AVATAR_RADIUS = 142


def build_welcome(bg_path: str, avatar_bytes: bytes) -> io.BytesIO:
    bg = Image.open(bg_path).convert("RGBA")
    d = AVATAR_RADIUS * 2
    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA").resize((d, d), Image.LANCZOS)
    mask = Image.new("L", (d * 4, d * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, d * 4 - 1, d * 4 - 1), fill=255)
    mask = mask.resize((d, d), Image.LANCZOS)
    cx, cy = AVATAR_CENTER
    bg.paste(avatar, (cx - AVATAR_RADIUS, cy - AVATAR_RADIUS), mask)
    out = io.BytesIO()
    bg.convert("RGB").save(out, "PNG")
    out.seek(0)
    return out

@bot.event
async def on_member_join(member: discord.Member):
    ch_id = get_setting(member.guild.id, "welcome_channel")
    channel = member.guild.get_channel(ch_id) if ch_id else None
    if not channel:
        return
    embed = discord.Embed(
        title=f"أهلاً بيك في {member.guild.name} 👋",
        description=f"نورتنا يا {member.mention}\nأنت العضو رقم **{member.guild.member_count}**",
        color=COLOR,
    )
    file = None
    if WELCOME_IMAGE.startswith("http"):
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_image(url=WELCOME_IMAGE)
    elif WELCOME_IMAGE and os.path.exists(WELCOME_IMAGE):
        try:
            avatar_bytes = await member.display_avatar.replace(size=512, static_format="png").read()
            buf = await asyncio.to_thread(build_welcome, WELCOME_IMAGE, avatar_bytes)
            file = discord.File(buf, filename="welcome.png")
            embed.set_image(url="attachment://welcome.png")
        except Exception as e:
            print("welcome image error:", e)
            embed.set_thumbnail(url=member.display_avatar.url)
    else:
        embed.set_thumbnail(url=member.display_avatar.url)
    await channel.send(content=member.mention, embed=embed, file=file)


# ---------------- اللفل ----------------
@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    key = (message.guild.id, message.author.id)
    now = time.time()
    if now - bot.xp_cooldowns.get(key, 0) >= XP_COOLDOWN and not message.content.startswith(PREFIX):
        bot.xp_cooldowns[key] = now
        db.execute("INSERT OR IGNORE INTO levels(guild_id, user_id) VALUES(?,?)", key)
        xp, level = db.execute(
            "SELECT xp, level FROM levels WHERE guild_id=? AND user_id=?", key
        ).fetchone()
        xp += random.randint(15, 25)
        if xp >= xp_needed(level):
            xp -= xp_needed(level)
            level += 1
            await message.channel.send(f"🎉 مبروك {message.author.mention}! وصلت **لفل {level}**")
        db.execute("UPDATE levels SET xp=?, level=? WHERE guild_id=? AND user_id=?", (xp, level, *key))
        db.commit()

    await bot.process_commands(message)


@bot.hybrid_command(name="rank", description="اعرض لفلك")
async def rank(ctx: commands.Context, member: discord.Member = None):
    member = member or ctx.author
    row = db.execute(
        "SELECT xp, level FROM levels WHERE guild_id=? AND user_id=?", (ctx.guild.id, member.id)
    ).fetchone()
    xp, level = row if row else (0, 0)
    need = xp_needed(level)
    filled = int(10 * xp / need)
    bar = "🟪" * filled + "⬛" * (10 - filled)
    embed = discord.Embed(title=f"لفل {member.display_name}", color=COLOR)
    embed.add_field(name="اللفل", value=str(level))
    embed.add_field(name="XP", value=f"{xp}/{need}")
    embed.add_field(name="التقدم", value=bar, inline=False)
    embed.set_thumbnail(url=member.display_avatar.url)
    await ctx.send(embed=embed)


@bot.hybrid_command(name="top", description="أعلى 10 في السيرفر")
async def top(ctx: commands.Context):
    rows = db.execute(
        "SELECT user_id, level, xp FROM levels WHERE guild_id=? ORDER BY level DESC, xp DESC LIMIT 10",
        (ctx.guild.id,),
    ).fetchall()
    if not rows:
        return await ctx.send("لسه مفيش حد عنده لفل.")
    lines = [f"**{i}.** <@{uid}> — لفل {lvl} ({xp} XP)" for i, (uid, lvl, xp) in enumerate(rows, 1)]
    await ctx.send(embed=discord.Embed(title="🏆 المتصدرين", description="\n".join(lines), color=COLOR))


# ---------------- أوامر الإعداد ----------------
@bot.hybrid_command(name="setwelcome", description="حدد روم الترحيب")
@commands.has_permissions(manage_guild=True)
async def setwelcome(ctx: commands.Context, channel: discord.TextChannel):
    set_setting(ctx.guild.id, "welcome_channel", channel.id)
    await ctx.send(f"✅ روم الترحيب: {channel.mention}")


@bot.hybrid_command(name="setticket", description="حدد كاتيجوري التكتات ورول الدعم")
@commands.has_permissions(manage_guild=True)
async def setticket(ctx: commands.Context, category: discord.CategoryChannel, support_role: discord.Role):
    set_setting(ctx.guild.id, "ticket_category", category.id)
    set_setting(ctx.guild.id, "support_role", support_role.id)
    await ctx.send(f"✅ الكاتيجوري: {category.name} | رول الدعم: {support_role.mention}")


@bot.hybrid_command(name="ticketpanel", description="ابعت لوحة فتح التكتات")
@commands.has_permissions(manage_guild=True)
async def ticketpanel(ctx: commands.Context):
    embed = discord.Embed(
        title="🎫 الدعم الفني",
        description="اضغط على الزر تحت لفتح تذكرة.",
        color=COLOR,
    )
    await ctx.channel.send(embed=embed, view=TicketPanel())
    if ctx.interaction:
        await ctx.send("تم.", ephemeral=True)


# ---------------- أوامر الإدارة ----------------
@bot.hybrid_command(name="lock", description="قفل الروم")
@commands.has_permissions(manage_channels=True)
async def lock(ctx: commands.Context):
    await ctx.channel.set_permissions(ctx.guild.default_role, send_messages=False)
    await ctx.send("🔒 تم قفل الروم.")


@bot.hybrid_command(name="unlock", description="فتح الروم")
@commands.has_permissions(manage_channels=True)
async def unlock(ctx: commands.Context):
    await ctx.channel.set_permissions(ctx.guild.default_role, send_messages=None)
    await ctx.send("🔓 تم فتح الروم.")


@bot.hybrid_command(name="addrole", description="إضافة رول لعضو")
@commands.has_permissions(manage_roles=True)
async def addrole(ctx: commands.Context, member: discord.Member, role: discord.Role):
    if role >= ctx.author.top_role and ctx.author != ctx.guild.owner:
        return await ctx.send("مينفعش تدي رول أعلى منك.")
    await member.add_roles(role)
    await ctx.send(f"✅ اتضاف {role.mention} لـ {member.mention}")


@bot.hybrid_command(name="clear", description="مسح رسائل")
@commands.has_permissions(manage_messages=True)
async def clear(ctx: commands.Context, amount: int = 10):
    await ctx.defer(ephemeral=True)
    deleted = await ctx.channel.purge(limit=min(amount, 100))
    await ctx.send(f"🧹 اتمسح {len(deleted)} رسالة.", delete_after=5)


@bot.hybrid_command(name="ping", description="سرعة البوت")
async def ping(ctx: commands.Context):
    await ctx.send(f"🏓 {round(bot.latency * 1000)}ms")


@bot.command(name="help")
async def help_cmd(ctx: commands.Context):
    embed = discord.Embed(title="الأوامر", color=COLOR)
    embed.add_field(name="لفل", value="`--rank` `--top`", inline=False)
    embed.add_field(name="إعداد", value="`--setwelcome` `--setticket` `--ticketpanel`", inline=False)
    embed.add_field(name="إدارة", value="`--lock` `--unlock` `--addrole` `--clear`", inline=False)
    await ctx.send(embed=embed)


@bot.event
async def on_command_error(ctx: commands.Context, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send("❌ مش معاك صلاحية للأمر ده.")
    elif isinstance(error, (commands.MissingRequiredArgument, commands.BadArgument)):
        await ctx.send("❌ الأمر ناقص أو فيه قيمة غلط.")
    elif isinstance(error, commands.CommandNotFound):
        return
    else:
        raise error


bot.run(os.environ["DISCORD_TOKEN"])
