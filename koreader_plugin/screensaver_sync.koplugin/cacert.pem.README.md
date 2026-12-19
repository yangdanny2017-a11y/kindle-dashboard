# 可选：自定义根证书 cacert.pem 说明

KOReader v2026.07.1 已内置较新的 OpenSSL / LuaSec。在绝大多数情况下，**无需**额外放置此文件即可直接访问 GitHub Pages 或 Cloudflare Pages HTTPS。

如果真机测试时遇到 `certificate verify failed` 等老固件证书报错，可以：

1. 从 curl 官方站点下载最新根证书：`https://curl.se/ca/cacert.pem`
2. 将其重命名为 `cacert.pem`，放到 `/mnt/us/koreader/plugins/screensaver_sync.koplugin/cacert.pem`
3. 插件会自动检测到该文件并作为 `cafile` 传给 `ssl.https` 进行校验。
