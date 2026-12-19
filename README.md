# Kindle Voyage 休眠屏保看板（GitHub Actions + KOReader）

零常开电脑、零根分区改动、与 **KOReader + QuickUI** 完美共存的 Kindle Voyage（5.13.6 + `v2026.07.1`）休眠屏保看板方案。

- **模块 A（云端渲染）**：GitHub Actions 按北京时间 `07:00–23:00` 每小时渲染一张 **`1072×1448` 8-bit 灰度 PNG** 并发布到 GitHub Pages。
- **模块 B（端上同步）**：KOReader 轻量插件 `screensaver_sync.koplugin`，通过内置 Lua HTTP/TLS 低功耗同步到 `/mnt/us/koreader/screensavers/dashboard.png`，实现**休眠即看板，唤醒秒回阅读**。

> [!CAUTION]
> **隐私提醒**：免费的 GitHub Pages 通常对应**公开仓库**。请不要将包含个人隐私笔记的完整 `My Clippings.txt` 提交到公开仓库（`.gitignore` 已默认忽略 `data/My Clippings.txt`）。如需展示个人书摘，建议只挑选**脱敏后的少量划线**写入 `data/quotes.txt`。

---

## 一、安全红线

本项目严格遵守以下原则：
1. 所有文件仅位于 `/mnt/us/` 用户区，**绝不执行 `mntroot rw`**，不修改 `/etc/upstart` 等根分区系统文件，不杀死 `lab126_gui` 或 `x` 图形框架。
2. 电量低于 **15%** 时自动跳过同步；所有网络请求短超时（≤10 秒，休眠前 ≤6 秒）。
3. 使用 `ETag / If-None-Match` 条件请求，`304 Not Modified` 时不写盘、不刷屏。
4. 原子写入：先写 `dashboard.png.tmp` 并校验 `\x89PNG` 文件头后才覆盖 `dashboard.png`，断网绝不破图黑屏。

---

## 二、Windows 本地一键预览

在 `D:\kindle_dashboard` 目录下运行：

```powershell
# 1. 安装轻量依赖（Pillow / PyYAML / requests / lunar-python）
pip install -r requirements.txt

# 2. 联网生成真实预览图 preview_dashboard.png
python render.py --preview

# 3. 离线占位快速核对排版
python render.py --preview --offline --seed 42
```

所有模块开关、城市（默认重庆）、币种、RSS 源均集中在 [`config.yaml`](config.yaml) 中，单个数据源超时会自动降级占位，不会导致整图失败。

---

## 三、导入脱敏书摘

默认使用 [`data/quotes.txt`](data/quotes.txt)（每行格式：`正文 || 书名`）。

如想使用 Kindle 原生 `My Clippings.txt`：
1. 从 Kindle `/mnt/us/documents/My Clippings.txt` 拷出后，**删去私人敏感笔记**；
2. 仅本地预览时可放到 `data/My Clippings.txt`（已加入 `.gitignore` 防误提交）；
3. 如需在公开 GitHub Actions 渲染，推荐将脱敏后的精选条目直接粘贴到 `data/quotes.txt`（长度 20–90 字最佳）。

---

## 四、开启 GitHub Pages（0 元云端自动渲染）

1. 在 GitHub 新建仓库（如 `kindle-dashboard`），将 `D:\kindle_dashboard` 推送到 `main` 分支（**严禁推送任何 `D:\kindle_bak` 备份文件**）。
2. 进入仓库 **Settings → Pages → Build and deployment → Source**，选择 **GitHub Actions**。
3. （可选）如需把英文科技标题自动浓缩为 ≤26 字中文一句话，在 **Settings → Secrets and variables → Actions** 中添加 `OPENAI_API_KEY` 或 `GEMINI_API_KEY`；未配置时自动保留原标题，免 Key 即可运行。
4. 进入 **Actions → Render Kindle Voyage Dashboard → Run workflow** 手动触发一次。
5. 部署成功后，你的图片直链为：
   ```
   https://<你的GitHub用户名>.github.io/<仓库名>/dashboard.png
   ```
   若国内直连波动，也可把生成图片镜像到 Cloudflare Pages 等任意 HTTPS 直链，在 Kindle 插件里直接替换 URL 即可，无需改代码。

---

## 五、部署插件到 Kindle Voyage

### 方式 1：USB 数据线一键部署（推荐）
将 Kindle 连上电脑进入 U 盘模式，然后执行：

```powershell
cd D:\kindle_dashboard
.\scripts\deploy_to_kindle.ps1
# 若未自动识别，可手动指定盘符：
# .\scripts\deploy_to_kindle.ps1 -DriveLetter E
```

### 方式 2：KOReader 内置 SSH 无线推送（端口 2222）
在 KOReader 中开启 SSH 服务后执行：

```powershell
.\scripts\deploy_to_kindle.ps1 -Mode ssh -KindleHost 192.168.1.50
```

脚本仅向 `/mnt/us/koreader/plugins/screensaver_sync.koplugin/` 复制文件并创建 `/mnt/us/koreader/screensavers/`，同时核验 `main.lua`。

---

## 六、KOReader 与 QuickUI 配置路径（精确菜单）

安全弹出 Kindle 并打开 **KOReader** 后：

1. **填写看板图片直链**
   - 顶栏菜单 → **工具（扳手图标） → 看板屏保同步 → 设置图片直链 URL**
   - 输入 `https://<用户名>.github.io/<仓库名>/dashboard.png` 并保存。
   - 点击 **立即同步看板壁纸** 测试拉取。

2. **绑定自定义休眠壁纸（防缓存关键！）**
   - 顶栏菜单 → **设置（齿轮图标） → 屏幕 → 屏保**
   - 屏保壁纸设为 **从指定目录读取自定义图片**（或 **自定义图片** → **选择目录**）
   - 选中目录：`/mnt/us/koreader/screensavers/`
   - **确认该目录内只有 `dashboard.png` 这一张图片**，这样每次休眠都会读取最新文件而不吃旧缓存。

3. **绑定到 QuickUI 快捷栏（一键手动刷新）**
   - 打开 QuickUI 配置菜单，在添加按钮/动作时选择 **全局（General） → 立即同步看板壁纸**（动作 ID：`screensaver_sync_now`）。

4. **落盘提醒**
   - 改完以上所有设置后，请**正常退出一次 KOReader**，确保配置完整写入磁盘。

---

## 七、真机 HTTPS 连通性自检

Kindle 5.13.6 系统自带 `curl` 与根证书较旧，请**以 KOReader 插件本身测试结果为准**（插件使用 KOReader 内置 LuaSec/OpenSSL）：
- 在菜单点击 **工具 → 看板屏保同步 → 查看同步状态与日志**；
- 若出现 `certificate verify failed` 等证书报错，可按 [`koreader_plugin/screensaver_sync.koplugin/cacert.pem.README.md`](koreader_plugin/screensaver_sync.koplugin/cacert.pem.README.md) 说明放置最新 `cacert.pem`，插件会自动加载。

---

## 八、一键卸载与还原

如需完全移除看板（零残留）：
1. 在 KOReader 中将 **设置 → 屏幕 → 屏保** 改回你原来的默认模式（如书籍封面）。
2. 连接电脑删除以下用户区目录/文件：
   - `/mnt/us/koreader/plugins/screensaver_sync.koplugin/`
   - `/mnt/us/koreader/screensavers/dashboard.png`
   - `/mnt/us/koreader/settings/screensaver_sync.lua`
3. 正常重启 KOReader 即可。
