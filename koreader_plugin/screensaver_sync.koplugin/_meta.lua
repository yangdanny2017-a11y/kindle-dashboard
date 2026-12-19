local _ = require("gettext")

return {
    name = "screensaver_sync",
    fullname = _("看板屏保同步"),
    description = _([[从 HTTPS 直链（GitHub Pages / Cloudflare Pages 等）低功耗同步 1072×1448 灰度看板壁纸到 /mnt/us/koreader/screensavers/dashboard.png。支持 ETag 304 跳过、低电量保护、原子写入与 QuickUI 快捷动作。]]),
    version = "1.0.0",
}
