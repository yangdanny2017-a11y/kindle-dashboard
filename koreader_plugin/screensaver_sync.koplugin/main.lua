--[[
  screensaver_sync.koplugin - KOReader 轻量无侵入看板壁纸同步插件
  适用环境：Kindle Voyage (5.13.6) + KOReader v2026.07.1 (kindlepw2)
  安全红线：
    - 仅操作 /mnt/us/koreader/ 用户区路径
    - 不执行 mntroot rw，不修改根分区，不杀系统进程
    - 优先使用 KOReader 内置 LuaSec/OpenSSL（若插件目录存在 cacert.pem 则自动加载）
    - 支持 ETag/If-None-Match 304 省电跳过、低电量 (<15%) 跳过、原子写入防破图
]]

local DataStorage = require("datastorage")
local Device = require("device")
local Dispatcher = require("dispatcher")
local InfoMessage = require("ui/widget/infomessage")
local InputDialog = require("ui/widget/inputdialog")
local LuaSettings = require("luasettings")
local NetworkMgr = require("ui/network/manager")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local lfs = require("libs/libkoreader-lfs")
local logger = require("logger")
local socketutil = require("socketutil")
local util = require("util")
local _ = require("gettext")

local http = require("socket.http")
local ltn12 = require("ltn12")
local https_ok, https = pcall(require, "ssl.https")

local PNG_SIG = "\137PNG\r\n\026\n"
local MIN_PNG_BYTES = 1024
local DEFAULT_DASHBOARD_URL = "https://yangdanny2017-a11y.github.io/kindle-dashboard/dashboard.png"
local DEFAULT_MIN_BATTERY = 15
local DEFAULT_INTERVAL_MIN = 60
local DEFAULT_TIMEOUT_SEC = 10
local FAIL_COOLDOWN_SEC = 5
local POLL_INTERVAL_SEC = 600
local MAX_REDIRECTS = 3

-- 允许绕过失败短冷却的阶梯重试触发源（仍受 last_success_ts + interval_min*60 约束）
local BYPASS_FAIL_COOLDOWN = {
    network_3s = true,
    init_20s = true,
    resume_25s = true,
    resume_45s = true,
}

local function shouldRetryAfter(ok, reason)
    if ok then
        return false
    end
    if reason == "disabled" or reason == "interval_not_reached" or reason == "no_url" or reason == "low_battery" then
        return false
    end
    return true
end

local ScreensaverSync = WidgetContainer:extend{
    name = "screensaver_sync",
    is_doc_only = false,
}

function ScreensaverSync:init()
    self.settings_path = DataStorage:getSettingsDir() .. "/screensaver_sync.lua"
    self:reloadSettings()
    self.default_target = DataStorage:getDataDir() .. "/screensavers/dashboard.png"
    self.plugin_dir = self.path or (DataStorage:getDataDir() .. "/plugins/screensaver_sync.koplugin")
    self.cafile = self.plugin_dir .. "/cacert.pem"
    self.is_syncing = false
    self.pending_callbacks = {}

    self:registerDispatcherActions()
    self.ui.menu:registerToMainMenu(self)

    -- 冷启动两段重试：第 5 秒尝试，未成功则第 20 秒兜底；并启动亮屏保底轮询
    self:scheduleOnce("init_5s", 5, function()
        local ok, rsn = self:maybeAutoSync("init_5s", DEFAULT_TIMEOUT_SEC)
        if shouldRetryAfter(ok, rsn) then
            self:scheduleOnce("init_20s", 15, function()
                self:maybeAutoSync("init_20s", DEFAULT_TIMEOUT_SEC)
            end)
        end
    end)
    self:schedulePollTimer()
end

function ScreensaverSync:reloadSettings()
    if self.settings_path then
        self.settings = LuaSettings:open(self.settings_path)
    end
end

function ScreensaverSync:scheduleOnce(key, delay_sec, fn)
    if not self.pending_callbacks then
        self.pending_callbacks = {}
    end
    local prev = self.pending_callbacks[key]
    if prev then
        UIManager:unschedule(prev)
        self.pending_callbacks[key] = nil
    end
    local wrapped
    wrapped = function()
        if self.pending_callbacks and self.pending_callbacks[key] == wrapped then
            self.pending_callbacks[key] = nil
        end
        fn()
    end
    self.pending_callbacks[key] = wrapped
    UIManager:scheduleIn(delay_sec, wrapped)
end

function ScreensaverSync:schedulePollTimer()
    self:scheduleOnce("poll_timer", POLL_INTERVAL_SEC, function()
        self:maybeAutoSync("timer", DEFAULT_TIMEOUT_SEC)
        self:schedulePollTimer()
    end)
end

function ScreensaverSync:unscheduleAll()
    if not self.pending_callbacks then
        return
    end
    for key, cb in pairs(self.pending_callbacks) do
        if cb then
            UIManager:unschedule(cb)
        end
        self.pending_callbacks[key] = nil
    end
end

function ScreensaverSync:registerDispatcherActions()
    Dispatcher:registerAction("screensaver_sync_now", {
        category = "none",
        event = "ScreensaverSyncNow",
        title = _("立即同步看板壁纸"),
        general = true,
    })
end

function ScreensaverSync:getSetting(key, default)
    local val = self.settings:readSetting(key)
    if val == nil then
        return default
    end
    return val
end

function ScreensaverSync:saveSetting(key, val)
    self:reloadSettings()
    self.settings:saveSetting(key, val)
    self.settings:flush()
end

function ScreensaverSync:getTargetPath()
    return self:getSetting("target_path", self.default_target)
end

function ScreensaverSync:getBatteryCapacity()
    local ok, cap = pcall(function()
        if Device:hasBattery() then
            local powerd = Device:getPowerDevice()
            if powerd and powerd.getCapacity then
                return powerd:getCapacity()
            end
        end
        return 100
    end)
    if ok and type(cap) == "number" then
        return cap
    end
    return 100
end

function ScreensaverSync:ensureParentDir(file_path)
    local dir = file_path:match("^(.*)/[^/]+$")
    if not dir or dir == "" then
        return false
    end
    if lfs.attributes(dir, "mode") == "directory" then
        return true
    end
    local ok = pcall(function()
        util.makePath(dir)
    end)
    if ok and lfs.attributes(dir, "mode") == "directory" then
        return true
    end
    return lfs.mkdir(dir) ~= nil
end

function ScreensaverSync:verifyPngFile(path)
    local f = io.open(path, "rb")
    if not f then
        return false, "无法打开临时文件"
    end
    local size = f:seek("end")
    if not size or size < MIN_PNG_BYTES then
        f:close()
        return false, "文件过小(" .. tostring(size or 0) .. "B)"
    end
    f:seek("set", 0)
    local head = f:read(8)
    f:close()
    if head ~= PNG_SIG then
        return false, "非合法 PNG 文件头"
    end
    return true, size
end

function ScreensaverSync:recordResult(status, err_msg, keep_etag, outcome, reason)
    self:reloadSettings()
    local now_ts = os.time()
    local now_str = os.date("%Y-%m-%d %H:%M:%S", now_ts)
    self.settings:saveSetting("last_attempt_ts", now_ts)
    self.settings:saveSetting("last_attempt_str", now_str)
    self.settings:saveSetting("last_status", tostring(status or ""))
    self.settings:saveSetting("last_error", tostring(err_msg or ""))
    if reason and reason ~= "" then
        self.settings:saveSetting("last_trigger", tostring(reason))
    end
    if outcome == "success" then
        self.settings:saveSetting("last_success_ts", now_ts)
        self.settings:saveSetting("last_sync_str", now_str)
        self.settings:saveSetting("last_fail_ts", 0)
    elseif outcome == "fail" then
        self.settings:saveSetting("last_fail_ts", now_ts)
    end
    if not keep_etag then
        self.settings:saveSetting("etag", "")
    end
    self.settings:flush()
end

function ScreensaverSync:resolveCaFile()
    local candidates = {
        self.cafile,
        DataStorage:getFullDataDir() .. "/ca-bundle.crt",
        DataStorage:getDataDir() .. "/certs/ca-bundle.crt",
        "/etc/ssl/certs/ca-certificates.crt",
    }
    for _, p in ipairs(candidates) do
        if p and lfs.attributes(p, "mode") == "file" then
            return p
        end
    end
    return nil
end

function ScreensaverSync:doHttpGet(url, etag, tmp_path, timeout_sec, redirects)
    redirects = redirects or 0
    if redirects > MAX_REDIRECTS then
        return nil, nil, "重定向次数过多"
    end

    local is_https = url:match("^https://") ~= nil
    if is_https and not https_ok then
        return nil, nil, "KOReader 未加载 ssl.https 模块"
    end

    local f, ferr = io.open(tmp_path, "wb")
    if not f then
        return nil, nil, "无法创建临时文件: " .. tostring(ferr)
    end

    local headers = {
        ["User-Agent"] = "KOReader-ScreensaverSync/1.0",
        ["Accept"] = "image/png,image/*;q=0.8,*/*;q=0.5",
    }
    if etag and etag ~= "" then
        headers["If-None-Match"] = etag
    end

    local req = {
        url = url,
        method = "GET",
        headers = headers,
        sink = ltn12.sink.file(f),
        redirect = false,
    }

    local insecure = self:getSetting("tls_insecure", false) == true
    local ca_found = nil
    if is_https then
        req.protocol = "any"
        req.options = { "all", "no_sslv2", "no_sslv3" }
        if insecure then
            req.verify = "none"
        else
            ca_found = self:resolveCaFile()
            if ca_found then
                req.cafile = ca_found
                req.verify = "peer"
            end
        end
    end

    socketutil:set_timeout(timeout_sec, timeout_sec)
    -- table 形式调用返回 4 个值：res (成功为 1, 失败为 nil), code (HTTP状态码或错误原因), headers, status_line
    local pcall_ok, res, code, resp_headers, status_line = pcall(function()
        if is_https then
            return https.request(req)
        end
        return http.request(req)
    end)
    socketutil:reset_timeout()

    logger.info(
        "ScreensaverSync: doHttpGet",
        "url=", url,
        "pcall_ok=", tostring(pcall_ok),
        "res=", tostring(res),
        "code=", tostring(code),
        "status=", tostring(status_line),
        "insecure=", tostring(insecure),
        "ca=", tostring(ca_found or "none")
    )

    if not pcall_ok then
        os.remove(tmp_path)
        return nil, nil, "请求异常: " .. tostring(res)
    end

    if not res then
        os.remove(tmp_path)
        local err_txt = tostring(code or "unknown")
        if err_txt:lower():find("cert") or err_txt:lower():find("issuer") or err_txt:lower():find("verify") then
            err_txt = err_txt .. "（可在菜单开启「跳过 TLS 校验」兜底或放置 cacert.pem）"
        end
        return nil, nil, "网络/TLS 失败: " .. err_txt
    end

    local status_code = tonumber(code)
    if not status_code then
        os.remove(tmp_path)
        return nil, nil, string.format("无效 HTTP 状态: res=%s code=%s status=%s", tostring(res), tostring(code), tostring(status_line))
    end

    -- 处理 301/302/303/307/308 跳转
    if (status_code == 301 or status_code == 302 or status_code == 303 or status_code == 307 or status_code == 308)
        and resp_headers and (resp_headers["location"] or resp_headers["Location"]) then
        os.remove(tmp_path)
        local loc = resp_headers["location"] or resp_headers["Location"]
        return self:doHttpGet(loc, etag, tmp_path, timeout_sec, redirects + 1)
    end

    return status_code, resp_headers, nil
end

function ScreensaverSync:syncNow(manual, max_timeout_override, reason)
    if self.is_syncing then
        return false, "busy"
    end

    reason = reason or (manual and "manual" or "auto")
    self:reloadSettings()

    local url = tostring(self:getSetting("url", DEFAULT_DASHBOARD_URL) or DEFAULT_DASHBOARD_URL):gsub("^%s+", ""):gsub("%s+$", "")
    if url == "" then
        self:recordResult("未配置 URL", "请先在菜单中填写 dashboard.png 直链", true, "skip", reason)
        if manual then
            UIManager:show(InfoMessage:new{
                text = _("请先在菜单「工具 → 看板屏保同步」中设置图片直链 URL。"),
                timeout = 4,
            })
        end
        return false, "no_url"
    end

    -- 低电量保护 (< 15%)
    local min_bat = tonumber(self:getSetting("min_battery", DEFAULT_MIN_BATTERY)) or DEFAULT_MIN_BATTERY
    local cap = self:getBatteryCapacity()
    if cap < min_bat then
        local msg = string.format("电量 %d%% 低于 %d%%，已跳过同步", cap, min_bat)
        logger.info("ScreensaverSync:", msg)
        self:recordResult("低电量跳过", msg, true, "skip", reason)
        if manual then
            UIManager:show(InfoMessage:new{ text = msg, timeout = 3 })
        end
        return false, "low_battery"
    end

    -- 联网状态检查：未连网跳过时不写任何冷却时间戳（绝不锁死后续自动重试）
    if not NetworkMgr:isConnected() then
        local msg = "当前未连接 Wi-Fi"
        logger.info("ScreensaverSync:", msg, "trigger=", reason)
        if manual then
            UIManager:show(InfoMessage:new{
                text = _("当前未连接 Wi-Fi，无法同步看板壁纸。"),
                timeout = 3,
            })
        end
        return false, "no_wifi"
    end

    local target_path = self:getTargetPath()
    if not self:ensureParentDir(target_path) then
        local msg = "无法创建目录: " .. tostring(target_path)
        logger.warn("ScreensaverSync:", msg)
        self:recordResult("目录错误", msg, true, "fail", reason)
        return false, msg
    end

    local tmp_path = target_path .. ".tmp"
    local etag = tostring(self:getSetting("etag", "") or "")
    local timeout_sec = tonumber(self:getSetting("timeout_sec", DEFAULT_TIMEOUT_SEC)) or DEFAULT_TIMEOUT_SEC
    if max_timeout_override and timeout_sec > max_timeout_override then
        timeout_sec = max_timeout_override
    end
    if timeout_sec > DEFAULT_TIMEOUT_SEC then
        timeout_sec = DEFAULT_TIMEOUT_SEC
    end

    self.is_syncing = true
    local status_code, resp_headers, err = self:doHttpGet(url, etag, tmp_path, timeout_sec, 0)
    self.is_syncing = false

    if err then
        logger.warn("ScreensaverSync:", err)
        self:recordResult("同步失败", err, true, "fail", reason)
        if manual then
            UIManager:show(InfoMessage:new{
                text = _("看板同步失败：") .. err,
                timeout = 4,
            })
        end
        return false, err
    end

    if status_code == 304 then
        os.remove(tmp_path)
        self:recordResult("304 未变化（跳过写入）", "", true, "success", reason)
        logger.info("ScreensaverSync: 304 Not Modified, skip write, trigger=", reason)
        if manual then
            UIManager:show(InfoMessage:new{
                text = _("看板已是最新（304），无需重复写入。"),
                timeout = 2,
            })
        end
        return true, "304"
    end

    if status_code ~= 200 then
        os.remove(tmp_path)
        local msg = "HTTP 状态码 " .. tostring(status_code)
        logger.warn("ScreensaverSync:", msg)
        self:recordResult("同步失败", msg, true, "fail", reason)
        if manual then
            UIManager:show(InfoMessage:new{
                text = _("看板同步失败：") .. msg,
                timeout = 4,
            })
        end
        return false, msg
    end

    local valid, vinfo = self:verifyPngFile(tmp_path)
    if not valid then
        os.remove(tmp_path)
        local msg = "校验失败：" .. tostring(vinfo)
        logger.warn("ScreensaverSync:", msg)
        self:recordResult("文件校验失败", msg, true, "fail", reason)
        if manual then
            UIManager:show(InfoMessage:new{
                text = _("下载的不是有效 PNG，已保留旧壁纸：") .. tostring(vinfo),
                timeout = 4,
            })
        end
        return false, msg
    end

    -- 原子替换目标文件（保护旧壁纸不破图）
    local ren_ok, ren_err = os.rename(tmp_path, target_path)
    if not ren_ok then
        -- 某些 FAT32 实现若目标已存在需先 remove 再 rename
        os.remove(target_path)
        ren_ok, ren_err = os.rename(tmp_path, target_path)
    end
    if not ren_ok then
        os.remove(tmp_path)
        local msg = "覆盖写入失败: " .. tostring(ren_err)
        logger.warn("ScreensaverSync:", msg)
        self:recordResult("写入失败", msg, true, "fail", reason)
        return false, msg
    end

    local new_etag = ""
    if resp_headers then
        new_etag = resp_headers["etag"] or resp_headers["ETag"] or ""
    end
    self:reloadSettings()
    self.settings:saveSetting("etag", tostring(new_etag))
    self.settings:flush()
    self:recordResult(string.format("成功 (200, %d KB)", math.floor(vinfo / 1024)), "", true, "success", reason)
    logger.info("ScreensaverSync: updated", target_path, vinfo, "bytes", "trigger=", reason)

    if manual then
        UIManager:show(InfoMessage:new{
            text = string.format(_("看板壁纸已更新（%d KB）。"), math.floor(vinfo / 1024)),
            timeout = 2,
        })
    end
    return true, "200"
end

function ScreensaverSync:maybeAutoSync(reason, max_timeout_override)
    self:reloadSettings()
    if not self:getSetting("auto_sync", true) then
        return false, "disabled"
    end
    local now_ts = os.time()
    local interval_min = tonumber(self:getSetting("interval_min", DEFAULT_INTERVAL_MIN)) or DEFAULT_INTERVAL_MIN
    local last_success_ts = tonumber(self:getSetting("last_success_ts", 0)) or 0
    local elapsed = now_ts - last_success_ts
    -- 时钟回退防御：elapsed < 0 时视为已过期并放行同步
    if last_success_ts > 0 and elapsed >= 0 and elapsed < interval_min * 60 then
        return false, "interval_not_reached"
    end
    if not BYPASS_FAIL_COOLDOWN[reason] then
        local last_fail_ts = tonumber(self:getSetting("last_fail_ts", 0)) or 0
        if last_fail_ts > 0 and (now_ts - last_fail_ts) >= 0 and (now_ts - last_fail_ts) < FAIL_COOLDOWN_SEC then
            return false, "fail_cooldown"
        end
    end
    logger.info("ScreensaverSync: auto sync triggered by", reason)
    local ok, res = self:syncNow(false, max_timeout_override, reason)
    if ok then
        -- 任一次成功（200/304）立即取消所有待执行阶梯兜底回调
        for _, k in ipairs({ "init_5s", "init_20s", "resume_10s", "resume_25s", "resume_45s" }) do
            if self.pending_callbacks and self.pending_callbacks[k] then
                UIManager:unschedule(self.pending_callbacks[k])
                self.pending_callbacks[k] = nil
            end
        end
    end
    return ok, res
end

-- QuickUI / Dispatcher 快捷动作入口
function ScreensaverSync:onScreensaverSyncNow()
    self:syncNow(true, DEFAULT_TIMEOUT_SEC, "manual")
    return true
end

function ScreensaverSync:onNetworkConnected()
    -- 延迟 3 秒触发，避免刚连上 Wi-Fi 时 DNS 未就绪
    self:scheduleOnce("network_3s", 3, function()
        self:maybeAutoSync("network_3s", DEFAULT_TIMEOUT_SEC)
    end)
end

function ScreensaverSync:onResume()
    -- 唤醒后清理旧定时器，按 10s / 25s / 45s 三段阶梯重试等待 Wi-Fi 就绪
    self:unscheduleAll()
    self:scheduleOnce("resume_10s", 10, function()
        local ok1, rsn1 = self:maybeAutoSync("resume_10s", DEFAULT_TIMEOUT_SEC)
        if shouldRetryAfter(ok1, rsn1) then
            self:scheduleOnce("resume_25s", 15, function()
                local ok2, rsn2 = self:maybeAutoSync("resume_25s", DEFAULT_TIMEOUT_SEC)
                if shouldRetryAfter(ok2, rsn2) then
                    self:scheduleOnce("resume_45s", 20, function()
                        self:maybeAutoSync("resume_45s", DEFAULT_TIMEOUT_SEC)
                    end)
                end
            end)
        end
    end)
    self:schedulePollTimer()
end

function ScreensaverSync:onSuspend()
    -- 休眠时不执行网络同步（不阻塞休眠），仅清理挂起回调
    self:unscheduleAll()
end

function ScreensaverSync:onCloseWidget()
    self:unscheduleAll()
end

function ScreensaverSync:showUrlDialog()
    local dialog
    dialog = InputDialog:new{
        title = _("设置看板图片直链 URL"),
        input = self:getSetting("url", DEFAULT_DASHBOARD_URL),
        input_hint = DEFAULT_DASHBOARD_URL,
        description = _("支持任意 HTTPS/HTTP 直链（GitHub Pages / Cloudflare Pages 等），修改后建议正常退出 KOReader 落盘。"),
        buttons = {
            {
                {
                    text = _("取消"),
                    id = "close",
                    callback = function()
                        UIManager:close(dialog)
                    end,
                },
                {
                    text = _("保存"),
                    is_enter_default = true,
                    callback = function()
                        local val = dialog:getInputText() or ""
                        val = val:gsub("^%s+", ""):gsub("%s+$", "")
                        self.settings:saveSetting("url", val)
                        self.settings:saveSetting("etag", "")
                        self.settings:flush()
                        UIManager:close(dialog)
                        UIManager:show(InfoMessage:new{
                            text = _("已保存看板 URL（并清空旧 ETag）。"),
                            timeout = 2,
                        })
                    end,
                },
            },
        },
    }
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

function ScreensaverSync:showIntervalDialog()
    local dialog
    dialog = InputDialog:new{
        title = _("自动同步间隔（分钟）"),
        input = tostring(self:getSetting("interval_min", DEFAULT_INTERVAL_MIN)),
        input_type = "number",
        buttons = {
            {
                {
                    text = _("取消"),
                    id = "close",
                    callback = function()
                        UIManager:close(dialog)
                    end,
                },
                {
                    text = _("保存"),
                    is_enter_default = true,
                    callback = function()
                        local n = tonumber(dialog:getInputText())
                        if n and n >= 10 then
                            self:saveSetting("interval_min", math.floor(n))
                            UIManager:close(dialog)
                            UIManager:show(InfoMessage:new{
                                text = string.format(_("同步间隔已设为 %d 分钟。"), math.floor(n)),
                                timeout = 2,
                            })
                        else
                            UIManager:show(InfoMessage:new{
                                text = _("请输入不小于 10 的数字（分钟）。"),
                                timeout = 2,
                            })
                        end
                    end,
                },
            },
        },
    }
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

function ScreensaverSync:showStatusDialog()
    self:reloadSettings()
    local insecure = self:getSetting("tls_insecure", false) == true
    local ca_found = self:resolveCaFile()
    local tls_desc
    if insecure then
        tls_desc = "已跳过校验 (verify=none)"
    elseif ca_found then
        tls_desc = "已校验 (" .. ca_found .. ")"
    else
        tls_desc = "使用内置 TLS（未见外部 CA）"
    end
    local text = table.concat({
        "目标文件：" .. self:getTargetPath(),
        "图片 URL：" .. (self:getSetting("url", DEFAULT_DASHBOARD_URL) ~= "" and self:getSetting("url", DEFAULT_DASHBOARD_URL) or "（未设置）"),
        "自动同步：" .. (self:getSetting("auto_sync", true) and "开启" or "关闭"),
        "同步间隔：" .. tostring(self:getSetting("interval_min", DEFAULT_INTERVAL_MIN)) .. " 分钟（失败短冷却 5 秒）",
        "当前电量：" .. tostring(self:getBatteryCapacity()) .. "%（阈值 <15% 跳过）",
        "TLS 证书：" .. tls_desc,
        "ETag：" .. (self:getSetting("etag", "") ~= "" and self:getSetting("etag", "") or "（无）"),
        "上次成功：" .. tostring(self:getSetting("last_sync_str", "从未同步")),
        "上次尝试：" .. tostring(self:getSetting("last_attempt_str", "从未尝试")),
        "上次结果：" .. tostring(self:getSetting("last_status", "无")),
        "触发来源：" .. tostring(self:getSetting("last_trigger", "无")),
        "最近错误：" .. (self:getSetting("last_error", "") ~= "" and self:getSetting("last_error", "") or "无"),
    }, "\n")
    UIManager:show(InfoMessage:new{
        text = text,
    })
end

function ScreensaverSync:addToMainMenu(menu_items)
    menu_items.screensaver_sync = {
        text = _("看板屏保同步"),
        sorting_hint = "tools",
        sub_item_table = {
            {
                text = _("立即同步看板壁纸"),
                callback = function()
                    self:syncNow(true, DEFAULT_TIMEOUT_SEC, "manual")
                end,
            },
            {
                text = _("设置图片直链 URL"),
                callback = function()
                    self:showUrlDialog()
                end,
            },
            {
                text = _("启用自动同步（唤醒/联网/定时）"),
                checked_func = function()
                    return self:getSetting("auto_sync", true)
                end,
                callback = function()
                    self:saveSetting("auto_sync", not self:getSetting("auto_sync", true))
                end,
            },
            {
                text = _("设置自动同步间隔（分钟）"),
                callback = function()
                    self:showIntervalDialog()
                end,
            },
            {
                text = _("查看同步状态与日志"),
                callback = function()
                    self:showStatusDialog()
                end,
            },
            {
                text = _("跳过 TLS 证书校验（老固件兜底）"),
                checked_func = function()
                    return self:getSetting("tls_insecure", false) == true
                end,
                callback = function()
                    self:saveSetting("tls_insecure", not (self:getSetting("tls_insecure", false) == true))
                end,
            },
            {
                text = _("清空 ETag（下次强制重拉）"),
                callback = function()
                    self:saveSetting("etag", "")
                    UIManager:show(InfoMessage:new{
                        text = _("已清空 ETag，下次同步将重新拉取完整图片。"),
                        timeout = 2,
                    })
                end,
            },
        },
    }
end

return ScreensaverSync
