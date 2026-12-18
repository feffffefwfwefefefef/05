import asyncio
import logging 
import logging.config
from database import db 
from config import Config  
from pyrogram import Client, __version__
from pyrogram.raw.all import layer 
from pyrogram.enums import ParseMode
from pyrogram.errors import FloodWait 
logging.config.fileConfig('logging.conf')
logging.getLogger().setLevel(logging.INFO)
logging.getLogger("pyrogram").setLevel(logging.ERROR)

class Bot(Client): 
    def __init__(self):
        super().__init__(
            Config.BOT_SESSION,
            api_hash=Config.API_HASH,
            api_id=Config.API_ID,
            plugins={
                "root": "plugins"
            },
            workers=50,
            bot_token=Config.BOT_TOKEN
        )
        self.log = logging

    async def start(self):
        await super().start()
        me = await self.get_me()
        logging.info(f"{me.first_name} with for pyrogram v{__version__} (Layer {layer}) started on @{me.username}.")
        import shutil
        if not shutil.which("ffprobe"):
            logging.error("ffprobe NOT FOUND - auto audio/subtitle/quality captions will not work. Install ffmpeg.")
        self.id = me.id
        self.username = me.username
        self.first_name = me.first_name
        self.set_parse_mode(ParseMode.DEFAULT)
        # Finish a /restart: the message is only marked successful once we are really back.
        try:
            import time
            marker = await db.pop_restart_marker()
            if marker and time.time() - marker.get("time", 0) < 900:
                took = int(time.time() - marker["time"])
                kind = "hard restart (fresh container)" if marker.get("hard") else "restart"
                await self.edit_message_text(
                    marker["chat_id"], marker["message_id"],
                    f"<b>✅ Bot restarted successfully</b>\n<i>{kind}, back online in {took}s.</i>")
        except Exception:
            logging.exception("Unable to confirm restart")
        # Restore active forwarding jobs silently.  The existing user message is
        # reused by the forwarding worker, so users do not see a restart notice.
        try:
            from plugins.regix import resume_forwardings
            await resume_forwardings(self)
        except Exception:
            logging.exception("Unable to restore forwarding jobs")

    async def stop(self, *args):
        msg = f"@{self.username} stopped. Bye."
        await super().stop()
        logging.info(msg)
   # bot developer @mr_jisshu
