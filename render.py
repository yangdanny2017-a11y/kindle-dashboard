#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Kindle Voyage 休眠屏保看板渲染器（1072×1448, 8-bit 灰度 PNG）

用法：
  python render.py --preview                 # 生成本地 preview_dashboard.png
  python render.py --output dist/dashboard.png
  python render.py --preview --offline       # 离线占位模式（快速检查排版）
"""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import random
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import requests
import yaml
from PIL import Image, ImageDraw, ImageFont

try:
    from lunar_python import Solar
except ImportError:
    Solar = None


BASE_DIR = Path(__file__).resolve().parent

# 灰度配色（仅高对比度黑白灰，确保 300 PPI 墨水屏锐利清晰）
WHITE = 255
BG_SOFT = 242
BORDER_SUBTLE = 190
GRAY_TEXT = 72
DARK_GRAY = 40
BLACK = 0

FONT_DOWNLOAD_URLS = {
    "regular": [
        "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Regular.otf",
        "https://raw.githubusercontent.com/googlefonts/noto-cjk/main/Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Regular.otf",
    ],
    "bold": [
        "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Bold.otf",
        "https://raw.githubusercontent.com/googlefonts/noto-cjk/main/Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Bold.otf",
    ],
}

LOCAL_FONT_CANDIDATES = {
    "regular": [
        r"C:\Windows\Fonts\Noto Sans SC (TrueType).otf",
        r"C:\Windows\Fonts\NotoSansSC-VF.ttf",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\Deng.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJKsc-Regular.otf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ],
    "bold": [
        r"C:\Windows\Fonts\Noto Sans SC Bold (TrueType).otf",
        r"C:\Windows\Fonts\Noto Sans SC Medium (TrueType).otf",
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\Dengb.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJKsc-Bold.otf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ],
}


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass
class WeatherData:
    city: str = "重庆"
    temp: Optional[float] = None
    temp_min: Optional[float] = None
    temp_max: Optional[float] = None
    precip_prob: Optional[int] = None
    weather_code: int = 2
    condition: str = "多云"
    ok: bool = False


@dataclass
class CoinData:
    symbol: str
    name: str
    price: Optional[float] = None
    change_24h: Optional[float] = None
    sparkline: List[float] = field(default_factory=list)
    ok: bool = False


@dataclass
class MarketSentiment:
    fng_value: Optional[int] = None
    fng_label: str = "--"
    fng_ok: bool = False
    funding_rates: Dict[str, Optional[float]] = field(default_factory=dict)
    funding_ok: bool = False
    btc_ma200_dev_pct: Optional[float] = None
    btc_rv14_pct: Optional[float] = None
    trend_ok: bool = False
    breadth_above: Optional[int] = None
    breadth_total: Optional[int] = None
    breadth_ok: bool = False


@dataclass
class NewsItem:
    source: str
    title: str
    lang: str = "zh"
    url: str = ""


@dataclass
class QuoteItem:
    text: str
    book: str
    ok: bool = True


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def load_config(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def get_now(tz_name: str) -> datetime:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone(timedelta(hours=8))
    return datetime.now(tz)


def http_get(
    url: str,
    timeout: int = 10,
    headers: Optional[Dict[str, str]] = None,
    params: Optional[Dict[str, Any]] = None,
) -> requests.Response:
    req_headers = {"User-Agent": "KindleVoyageDashboard/1.0"}
    if headers:
        req_headers.update(headers)
    resp = requests.get(url, headers=req_headers, params=params, timeout=timeout)
    resp.raise_for_status()
    return resp


def resolve_font_file(kind: str, cfg_display: Dict[str, Any]) -> Optional[Path]:
    explicit = str(cfg_display.get(f"font_{kind}", "") or "").strip()
    if explicit:
        p = Path(explicit)
        if not p.is_absolute():
            p = BASE_DIR / p
        if p.exists() and p.stat().st_size > 100_000:
            return p

    cache_dir = BASE_DIR / str(cfg_display.get("font_cache_dir", "fonts") or "fonts")
    cached = cache_dir / f"NotoSansSC-{kind}.otf"
    if cached.exists() and cached.stat().st_size > 1_000_000:
        return cached

    for candidate in LOCAL_FONT_CANDIDATES.get(kind, []):
        p = Path(candidate)
        if p.exists() and p.stat().st_size > 100_000:
            return p

    # 自动下载开源 Noto Sans CJK SC 字体到缓存目录
    cache_dir.mkdir(parents=True, exist_ok=True)
    for url in FONT_DOWNLOAD_URLS.get(kind, []):
        try:
            print(f"[font] 正在下载 {kind} 字体: {url}")
            resp = requests.get(url, timeout=25)
            resp.raise_for_status()
            if len(resp.content) > 1_000_000:
                cached.write_bytes(resp.content)
                return cached
        except Exception as exc:
            print(f"[font] 下载失败 ({url}): {exc}")

    return None


class FontBook:
    def __init__(self, regular_path: Optional[Path], bold_path: Optional[Path]):
        self.regular_path = regular_path
        self.bold_path = bold_path or regular_path
        self._cache: Dict[Tuple[str, int], ImageFont.FreeTypeFont] = {}

    def get(self, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
        key = ("b" if bold else "r", size)
        if key not in self._cache:
            target = self.bold_path if bold else self.regular_path
            if target and target.exists():
                self._cache[key] = ImageFont.truetype(str(target), size)
            else:
                self._cache[key] = ImageFont.load_default()
        return self._cache[key]


def measure_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> Tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])


def wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int = 2,
) -> List[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []

    lines: List[str] = []
    remaining = text

    while remaining and len(lines) < max_lines:
        if measure_text(draw, remaining, font)[0] <= max_width:
            lines.append(remaining)
            remaining = ""
            break

        # 二分查找当前行最大可容纳字符数
        lo, hi = 1, len(remaining)
        best = 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if measure_text(draw, remaining[:mid], font)[0] <= max_width:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1

        # 尽量不在英文单词中间硬切，并避免中文句末标点孤立出现在行首
        cut = best
        if cut < len(remaining):
            ch_cur = remaining[cut - 1]
            ch_next = remaining[cut]
            if ch_cur.isascii() and ch_next.isascii() and ch_cur.isalnum() and ch_next.isalnum():
                space_idx = remaining.rfind(" ", 0, cut)
                if space_idx > cut // 2:
                    cut = space_idx
            elif ch_next in "。，、；：！？）》】”’.,;:!?" and cut > 1:
                if measure_text(draw, remaining[: cut + 1], font)[0] <= max_width + 18:
                    cut += 1
                else:
                    cut -= 1

        line = remaining[:cut].rstrip()
        remaining = remaining[cut:].lstrip()

        if len(lines) == max_lines - 1 and remaining:
            # 最后一行截断并补省略号
            while line and measure_text(draw, line + "…", font)[0] > max_width:
                line = line[:-1].rstrip()
            lines.append(line + "…")
            remaining = ""
        else:
            lines.append(line)

    return lines


def format_lunar(now: datetime) -> str:
    if Solar is None:
        return ""
    try:
        solar = Solar.fromYmd(now.year, now.month, now.day)
        lunar = solar.getLunar()
        jie_qi = lunar.getJieQi()
        base = f"{lunar.getYearInGanZhi()}年 {lunar.getMonthInChinese()}月{lunar.getDayInChinese()}"
        if jie_qi:
            return f"{base} · 今日{jie_qi}"
        nxt = lunar.getNextJieQi()
        if nxt:
            nxt_solar = nxt.getSolar()
            nxt_date = datetime(nxt_solar.getYear(), nxt_solar.getMonth(), nxt_solar.getDay()).date()
            diff_days = (nxt_date - now.date()).days
            if 0 < diff_days <= 16:
                return f"{base} · {nxt.getName()}前{diff_days}天"
            return f"{base} · 下节气{nxt.getName()}"
        return base
    except Exception:
        return ""


def wmo_code_to_zh(code: int) -> str:
    if code == 0:
        return "晴"
    if code in (1, 2):
        return "多云"
    if code == 3:
        return "阴"
    if code in (45, 48):
        return "雾"
    if code in (51, 53, 55, 56, 57):
        return "毛毛雨"
    if code in (61, 63, 66, 80, 81):
        return "小雨"
    if code in (65, 67, 82):
        return "大雨"
    if code in (71, 73, 75, 77, 85, 86):
        return "雪"
    if code in (95, 96, 99):
        return "雷阵雨"
    return "多云"


def fng_label_zh(value: Optional[int], english: str = "") -> str:
    if value is None:
        return "--"
    if value <= 24:
        return "极度恐慌"
    if value <= 44:
        return "恐慌"
    if value <= 55:
        return "中性"
    if value <= 75:
        return "贪婪"
    return "极度贪婪"


# ---------------------------------------------------------------------------
# 数据抓取模块（每个模块独立容错，绝不阻断整体渲染）
# ---------------------------------------------------------------------------

def fetch_weather(cfg: Dict[str, Any], timeout: int, offline: bool) -> WeatherData:
    city = str(cfg.get("city", "重庆"))
    if offline:
        return WeatherData(
            city=city, temp=13.0, temp_min=9.0, temp_max=16.0,
            precip_prob=25, weather_code=2, condition="多云", ok=True
        )
    lat = cfg.get("latitude", 29.5630)
    lon = cfg.get("longitude", 106.5516)
    unit = cfg.get("unit", "celsius")
    try:
        resp = http_get(
            "https://api.open-meteo.com/v1/forecast",
            timeout=timeout,
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,weather_code",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "temperature_unit": unit,
                "timezone": "Asia/Shanghai",
                "forecast_days": 1,
            },
        )
        data = resp.json()
        cur = data.get("current", {})
        daily = data.get("daily", {})
        code = int(cur.get("weather_code", 2))
        t_max_list = daily.get("temperature_2m_max") or [None]
        t_min_list = daily.get("temperature_2m_min") or [None]
        prob_list = daily.get("precipitation_probability_max") or [None]
        return WeatherData(
            city=city,
            temp=float(cur["temperature_2m"]) if cur.get("temperature_2m") is not None else None,
            temp_min=float(t_min_list[0]) if t_min_list[0] is not None else None,
            temp_max=float(t_max_list[0]) if t_max_list[0] is not None else None,
            precip_prob=int(prob_list[0]) if prob_list[0] is not None else None,
            weather_code=code,
            condition=wmo_code_to_zh(code),
            ok=True,
        )
    except Exception as exc:
        print(f"[weather] 抓取失败，降级占位: {exc}")
        return WeatherData(city=city, condition="暂不可用", ok=False)


def _sample_sparkline(points: List[float], target: int = 28) -> List[float]:
    if not points:
        return []
    if len(points) <= target:
        return points
    step = (len(points) - 1) / float(target - 1)
    return [points[int(round(i * step))] for i in range(target)]


def _fetch_coingecko_coins(coins_cfg: List[Dict[str, Any]], vs: str, timeout: int) -> Dict[str, CoinData]:
    ids = ",".join(c["coingecko_id"] for c in coins_cfg)
    resp = http_get(
        "https://api.coingecko.com/api/v3/coins/markets",
        timeout=timeout,
        params={
            "vs_currency": vs,
            "ids": ids,
            "sparkline": "true",
            "price_change_percentage": "24h",
        },
    )
    rows = resp.json()
    by_id = {r.get("id"): r for r in rows if isinstance(r, dict)}
    result: Dict[str, CoinData] = {}
    for c in coins_cfg:
        sym = c["symbol"]
        row = by_id.get(c["coingecko_id"])
        if not row:
            continue
        sp = (row.get("sparkline_in_7d") or {}).get("price") or []
        result[sym] = CoinData(
            symbol=sym,
            name=c.get("name", sym),
            price=float(row["current_price"]) if row.get("current_price") is not None else None,
            change_24h=float(row["price_change_percentage_24h"]) if row.get("price_change_percentage_24h") is not None else None,
            sparkline=_sample_sparkline([float(x) for x in sp if x is not None], 28),
            ok=True,
        )
    return result


def _fetch_okx_coin(coin_cfg: Dict[str, Any], timeout: int) -> Optional[CoinData]:
    inst = coin_cfg.get("okx_inst")
    if not inst:
        return None
    t_resp = http_get("https://www.okx.com/api/v5/market/ticker", timeout=timeout, params={"instId": inst})
    rows = (t_resp.json() or {}).get("data") or []
    if not rows:
        return None
    row = rows[0]
    last_p = float(row["last"])
    open_24 = float(row["open24h"]) if row.get("open24h") else last_p
    chg = ((last_p - open_24) / open_24 * 100.0) if open_24 else 0.0
    spark: List[float] = []
    try:
        c_resp = http_get(
            "https://www.okx.com/api/v5/market/candles",
            timeout=timeout,
            params={"instId": inst, "bar": "6H", "limit": "28"},
        )
        candles = (c_resp.json() or {}).get("data") or []
        spark = [float(x[4]) for x in reversed(candles) if len(x) > 4]
    except Exception:
        pass
    return CoinData(
        symbol=coin_cfg["symbol"],
        name=coin_cfg.get("name", coin_cfg["symbol"]),
        price=last_p,
        change_24h=chg,
        sparkline=spark,
        ok=True,
    )


def fetch_crypto(cfg: Dict[str, Any], timeout: int, offline: bool) -> List[CoinData]:
    coins_cfg = cfg.get("coins") or []
    if offline:
        return [
            CoinData(
                symbol="BTC", name="Bitcoin", price=89420.0, change_24h=2.41,
                sparkline=[84100, 84500, 85200, 84900, 86000, 85800, 87100, 86900, 87800, 88500, 88200, 89420],
                ok=True,
            ),
            CoinData(
                symbol="ETH", name="Ethereum", price=3128.5, change_24h=-1.18,
                sparkline=[3240, 3260, 3220, 3190, 3210, 3180, 3165, 3175, 3150, 3140, 3158, 3128.5],
                ok=True,
            ),
            CoinData(
                symbol="SOL", name="Solana", price=194.62, change_24h=4.76,
                sparkline=[176, 179, 181, 180, 184, 183, 187, 186, 190, 188, 192, 194.62],
                ok=True,
            ),
        ]

    vs = str(cfg.get("vs_currency", "usd")).lower()
    out: List[CoinData] = []
    missing_cfgs: List[Dict[str, Any]] = []

    # 主接口：OKX 公开 v5（规避美国 GitHub Runner 对 Binance 451 封锁）
    for c in coins_cfg:
        item = None
        try:
            item = _fetch_okx_coin(c, timeout)
        except Exception as exc:
            print(f"[crypto] {c['symbol']} OKX 主接口失败: {exc}")
        if item and item.ok:
            out.append(item)
        else:
            missing_cfgs.append(c)
            out.append(CoinData(symbol=c["symbol"], name=c.get("name", c["symbol"]), ok=False))

    # 兜底接口：CoinGecko 公开 API
    if missing_cfgs:
        try:
            cg_map = _fetch_coingecko_coins(missing_cfgs, vs, timeout)
            out = [cg_map.get(item.symbol, item) if not item.ok else item for item in out]
        except Exception as exc:
            print(f"[crypto] CoinGecko 兜底失败: {exc}")

    return out


def _fetch_okx_daily_closes(inst_id: str, limit: int, timeout: int) -> List[float]:
    resp = http_get(
        "https://www.okx.com/api/v5/market/candles",
        timeout=timeout,
        params={"instId": inst_id, "bar": "1D", "limit": str(limit)},
    )
    rows = (resp.json() or {}).get("data") or []
    # OKX 返回为时间倒序，反转后为正序收盘价
    return [float(x[4]) for x in reversed(rows) if isinstance(x, list) and len(x) > 4]


def fetch_sentiment(cfg: Dict[str, Any], timeout: int, offline: bool) -> MarketSentiment:
    if offline:
        return MarketSentiment(
            fng_value=68, fng_label="贪婪", fng_ok=True,
            funding_rates={"BTC": 0.00010, "ETH": 0.00008, "SOL": 0.00032},
            funding_ok=True,
            btc_ma200_dev_pct=-6.2,
            btc_rv14_pct=48.0,
            trend_ok=True,
            breadth_above=3,
            breadth_total=10,
            breadth_ok=True,
        )

    sent = MarketSentiment()

    # 1. 恐慌贪婪指数（Alternative.me）
    if cfg.get("show_fear_greed", True):
        try:
            resp = http_get("https://api.alternative.me/fng/?limit=1", timeout=timeout)
            rows = (resp.json() or {}).get("data") or []
            if rows:
                val = int(rows[0]["value"])
                sent.fng_value = val
                sent.fng_label = fng_label_zh(val, rows[0].get("value_classification", ""))
                sent.fng_ok = True
        except Exception as exc:
            print(f"[fng] 恐慌贪婪指数抓取失败: {exc}")

    # 2. BTC/ETH/SOL 永续合约资金费率（OKX 公开 v5）
    if cfg.get("show_funding_rate", True):
        coins_cfg = cfg.get("coins") or []
        ok_count = 0
        for c in coins_cfg[:3]:
            sym = str(c.get("symbol", ""))
            swap_inst = c.get("okx_swap_inst") or f"{sym}-USDT-SWAP"
            try:
                data = http_get(
                    "https://www.okx.com/api/v5/public/funding-rate",
                    timeout=timeout,
                    params={"instId": swap_inst},
                ).json()
                rows = data.get("data") or []
                if rows and rows[0].get("fundingRate") is not None:
                    sent.funding_rates[sym] = float(rows[0]["fundingRate"])
                    ok_count += 1
            except Exception as exc:
                print(f"[funding] OKX {swap_inst} 抓取失败: {exc}")
                sent.funding_rates[sym] = None
        sent.funding_ok = ok_count > 0

    # 3. BTC 200 日均线偏离度 + 14 日已实现波动率（RV14）
    if cfg.get("show_ma200_rv14", True):
        ma_days = int(cfg.get("ma_long_days", 200))
        rv_days = int(cfg.get("rv_days", 14))
        try:
            closes = _fetch_okx_daily_closes("BTC-USDT", max(ma_days, rv_days + 1), timeout)
            if len(closes) >= ma_days:
                ma200 = sum(closes[-ma_days:]) / float(ma_days)
                if ma200 > 0:
                    sent.btc_ma200_dev_pct = (closes[-1] - ma200) / ma200 * 100.0
            if len(closes) >= rv_days + 1:
                recent = closes[-(rv_days + 1):]
                rets = [math.log(recent[i] / recent[i - 1]) for i in range(1, len(recent)) if recent[i - 1] > 0 and recent[i] > 0]
                if len(rets) >= 2:
                    mean_r = sum(rets) / float(len(rets))
                    var = sum((r - mean_r) ** 2 for r in rets) / float(len(rets) - 1)
                    sent.btc_rv14_pct = math.sqrt(var) * math.sqrt(365.0) * 100.0
            sent.trend_ok = (sent.btc_ma200_dev_pct is not None) or (sent.btc_rv14_pct is not None)
        except Exception as exc:
            print(f"[trend] BTC MA200/RV14 计算失败: {exc}")

    # 4. Top 10 主流币广度（收盘价站上 MA30 占比）
    if cfg.get("show_breadth", True):
        b_coins = cfg.get("breadth_coins") or []
        b_days = int(cfg.get("breadth_ma_days", 30))
        above = 0
        total = 0
        for inst in b_coins:
            try:
                closes = _fetch_okx_daily_closes(str(inst), b_days, timeout)
                if len(closes) >= b_days:
                    ma_val = sum(closes[-b_days:]) / float(b_days)
                    total += 1
                    if closes[-1] > ma_val:
                        above += 1
            except Exception as exc:
                print(f"[breadth] {inst} 拉取失败: {exc}")
        if total > 0:
            sent.breadth_above = above
            sent.breadth_total = total
            sent.breadth_ok = True

    return sent


def _clean_title(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _parse_rss_items(xml_bytes: bytes, source: str, lang: str, limit: int = 4) -> List[NewsItem]:
    items: List[NewsItem] = []
    root = ET.fromstring(xml_bytes)

    # RSS 2.0
    for elem in root.findall(".//item")[:limit]:
        title = _clean_title(elem.findtext("title") or "")
        link = (elem.findtext("link") or "").strip()
        if title:
            items.append(NewsItem(source=source, title=title, lang=lang, url=link))

    # Atom fallback
    if not items:
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for elem in root.findall(".//a:entry", ns)[:limit]:
            title = _clean_title(elem.findtext("a:title", default="", namespaces=ns))
            link_el = elem.find("a:link", ns)
            link = link_el.attrib.get("href", "") if link_el is not None else ""
            if title:
                items.append(NewsItem(source=source, title=title, lang=lang, url=link))

    return items


def _maybe_summarize_en_title(title: str, cfg: Dict[str, Any], timeout: int) -> str:
    if cfg.get("ai_summary", "auto") == "off":
        return title
    max_chars = int(cfg.get("max_summary_chars", 26))
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()

    prompt = f"把下面这条科技新闻标题翻译并浓缩为不超过{max_chars}个字的简洁中文一句话，不要引号和句号：\n{title}"

    if openai_key:
        try:
            resp = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"},
                json={
                    "model": cfg.get("openai_model", "gpt-4o-mini"),
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 80,
                    "temperature": 0.2,
                },
                timeout=timeout,
            )
            resp.raise_for_status()
            out = resp.json()["choices"][0]["message"]["content"].strip().strip("“”\"'。.")
            if out:
                return out[:max_chars]
        except Exception as exc:
            print(f"[news-ai] OpenAI 摘要失败，保留原标题: {exc}")

    if gemini_key:
        try:
            model = cfg.get("gemini_model", "gemini-2.0-flash")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
            resp = requests.post(
                url,
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            out = data["candidates"][0]["content"]["parts"][0]["text"].strip().strip("“”\"'。.")
            if out:
                return out[:max_chars]
        except Exception as exc:
            print(f"[news-ai] Gemini 摘要失败，保留原标题: {exc}")

    return title


def fetch_news(cfg: Dict[str, Any], timeout: int, offline: bool) -> Tuple[List[NewsItem], bool]:
    max_items = int(cfg.get("max_items", 3))
    if offline:
        return [
            NewsItem("少数派", "用极简规则管理信息流：把每天的新闻阅读压到十分钟内"),
            NewsItem("36氪", "端侧小模型推理能耗大幅下降，老硬件也能流畅运行轻量助手"),
            NewsItem("Hacker News", "Show HN: Minimal e-ink dashboard built with pure Python and Pillow"),
        ][:max_items], True

    feeds = cfg.get("feeds") or []
    buckets: List[List[NewsItem]] = []
    for feed in feeds:
        url = feed.get("url")
        if not url:
            continue
        name = str(feed.get("name", "RSS"))
        lang = str(feed.get("lang", "zh"))
        try:
            resp = http_get(url, timeout=timeout)
            parsed = _parse_rss_items(resp.content, name, lang, limit=4)
            if parsed:
                buckets.append(parsed)
        except Exception as exc:
            print(f"[news] 源 {name} 抓取失败: {exc}")

    # 轮询混排去重，确保来源多样化
    picked: List[NewsItem] = []
    seen = set()
    for idx in range(4):
        for bucket in buckets:
            if idx < len(bucket):
                it = bucket[idx]
                key = it.title.lower()[:32]
                if key not in seen:
                    seen.add(key)
                    picked.append(it)
            if len(picked) >= max_items:
                break
        if len(picked) >= max_items:
            break

    if not picked:
        return [NewsItem("提示", "暂未拉取到最新资讯，稍后自动重试")], False

    # 对英文标题做可选 AI 浓缩
    for it in picked:
        if it.lang == "en" or (sum(1 for ch in it.title if ch.isascii() and ch.isalpha()) > len(it.title) * 0.6):
            it.title = _maybe_summarize_en_title(it.title, cfg, timeout)

    return picked, True


def _parse_clippings(path: Path, min_chars: int, max_chars: int) -> List[QuoteItem]:
    if not path.exists():
        return []
    raw = path.read_text(encoding="utf-8-sig", errors="ignore")
    entries = raw.split("==========")
    out: List[QuoteItem] = []
    for block in entries:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        if len(lines) < 3:
            continue
        book = re.sub(r"\s*\([^)]*\)\s*$", "", lines[0]).strip()
        body = " ".join(lines[2:]).strip()
        if min_chars <= len(body) <= max_chars and book:
            out.append(QuoteItem(text=body, book=book, ok=True))
    return out


def _parse_quotes_file(path: Path, min_chars: int, max_chars: int) -> List[QuoteItem]:
    if not path.exists():
        return []
    out: List[QuoteItem] = []
    for line in path.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "||" in s:
            body, book = [p.strip() for p in s.split("||", 1)]
        elif "——" in s:
            body, book = [p.strip() for p in s.rsplit("——", 1)]
        else:
            body, book = s, "读书笔记"
        if min_chars <= len(body) <= max_chars:
            out.append(QuoteItem(text=body, book=book.strip("《》 "), ok=True))
    return out


def fetch_quote(cfg: Dict[str, Any], seed: Optional[int] = None) -> QuoteItem:
    min_c = int(cfg.get("min_chars", 20))
    max_c = int(cfg.get("max_chars", 90))
    clip_path = BASE_DIR / str(cfg.get("clippings_path", "data/My Clippings.txt"))
    fb_path = BASE_DIR / str(cfg.get("fallback_path", "data/quotes.txt"))

    pool = _parse_clippings(clip_path, min_c, max_c)
    if not pool:
        pool = _parse_quotes_file(fb_path, min_c, max_c)
    if not pool:
        return QuoteItem("保持温和的怀疑，保持诚实的好奇，时间会帮我们筛掉绝大多数噪音。", "内置书摘", ok=False)

    rng = random.Random(seed) if seed is not None else random.SystemRandom()
    return rng.choice(pool)


# ---------------------------------------------------------------------------
# 高对比度矢量绘图组件（300 PPI 墨水屏优化）
# ---------------------------------------------------------------------------

def draw_weather_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int, size: int, code: int) -> None:
    """绘制粗线条纯黑黑白天气矢量图标"""
    r = size // 2
    stroke = max(4, size // 18)

    def draw_sun(sx: int, sy: int, sr: int) -> None:
        draw.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=WHITE, outline=BLACK, width=stroke)
        for deg in range(0, 360, 45):
            rad = math.radians(deg)
            x1 = sx + int(math.cos(rad) * (sr + stroke + 3))
            y1 = sy + int(math.sin(rad) * (sr + stroke + 3))
            x2 = sx + int(math.cos(rad) * (sr + stroke + 12))
            y2 = sy + int(math.sin(rad) * (sr + stroke + 12))
            draw.line((x1, y1, x2, y2), fill=BLACK, width=stroke)

    def draw_cloud(ox: int, oy: int, w: int, h: int, fill_color: int = WHITE) -> None:
        # 粗线条极简云朵
        left = ox - w // 2
        right = ox + w // 2
        bottom = oy + h // 2
        draw.ellipse((left, bottom - int(h * 0.72), left + int(w * 0.50), bottom), fill=fill_color, outline=BLACK, width=stroke)
        draw.ellipse((left + int(w * 0.22), bottom - h, right - int(w * 0.16), bottom - int(h * 0.15)), fill=fill_color, outline=BLACK, width=stroke)
        draw.ellipse((right - int(w * 0.44), bottom - int(h * 0.65), right, bottom), fill=fill_color, outline=BLACK, width=stroke)
        draw.rectangle((left + int(w * 0.22), bottom - int(h * 0.48), right - int(w * 0.20), bottom - stroke // 2), fill=fill_color)
        draw.line((left + int(w * 0.16), bottom, right - int(w * 0.16), bottom), fill=BLACK, width=stroke)

    if code == 0:
        draw_sun(cx, cy, int(r * 0.46))
    elif code in (1, 2):
        draw_sun(cx + int(r * 0.26), cy - int(r * 0.22), int(r * 0.30))
        draw_cloud(cx - int(r * 0.08), cy + int(r * 0.14), int(size * 0.78), int(size * 0.48), WHITE)
    elif code == 3:
        draw_cloud(cx + int(r * 0.10), cy - int(r * 0.10), int(size * 0.68), int(size * 0.42), BG_SOFT)
        draw_cloud(cx - int(r * 0.06), cy + int(r * 0.12), int(size * 0.80), int(size * 0.48), WHITE)
    elif code in (45, 48):
        draw_cloud(cx, cy - int(r * 0.14), int(size * 0.78), int(size * 0.42), WHITE)
        for i in range(2):
            yy = cy + int(r * (0.28 + i * 0.26))
            draw.line((cx - int(r * 0.58), yy, cx + int(r * 0.58), yy), fill=BLACK, width=stroke)
    elif code in (71, 73, 75, 77, 85, 86):
        draw_cloud(cx, cy - int(r * 0.16), int(size * 0.80), int(size * 0.46), WHITE)
        for dx in (-22, 0, 22):
            draw.ellipse((cx + dx - 4, cy + int(r * 0.34), cx + dx + 4, cy + int(r * 0.34) + 8), fill=BLACK)
    elif code in (95, 96, 99):
        draw_cloud(cx, cy - int(r * 0.18), int(size * 0.82), int(size * 0.46), WHITE)
        bolt = [
            (cx + 4, cy + int(r * 0.10)),
            (cx - 10, cy + int(r * 0.40)),
            (cx + 2, cy + int(r * 0.40)),
            (cx - 8, cy + int(r * 0.74)),
        ]
        draw.line(bolt, fill=BLACK, width=stroke + 1)
    else:
        # 雨
        draw_cloud(cx, cy - int(r * 0.18), int(size * 0.82), int(size * 0.46), WHITE)
        for dx in (-22, 0, 22):
            x0 = cx + dx
            y0 = cy + int(r * 0.24)
            draw.line((x0, y0, x0 - 8, y0 + 20), fill=BLACK, width=stroke)


def draw_sparkline(
    draw: ImageDraw.ImageDraw,
    box: Tuple[int, int, int, int],
    values: List[float],
) -> None:
    x0, y0, x1, y1 = box
    w = x1 - x0
    h = y1 - y0
    if len(values) < 2:
        mid_y = (y0 + y1) // 2
        draw.line((x0, mid_y, x1, mid_y), fill=BORDER_SUBTLE, width=2)
        return

    vmin = min(values)
    vmax = max(values)
    span = vmax - vmin
    pad_y = 6

    coords: List[Tuple[int, int]] = []
    for i, val in enumerate(values):
        px = x0 + int(i / float(len(values) - 1) * w)
        if span <= 1e-9:
            py = y0 + h // 2
        else:
            norm = (val - vmin) / span
            py = y1 - pad_y - int(norm * (h - pad_y * 2))
        coords.append((px, py))

    # 底部极淡灰阴影填充，提高墨水屏趋势辨识度
    poly = [(coords[0][0], y1)] + coords + [(coords[-1][0], y1)]
    draw.polygon(poly, fill=BG_SOFT)
    # 基准参考线
    draw.line((x0, y1, x1, y1), fill=BLACK, width=2)
    # 主走势折线（3px 纯黑粗线）
    draw.line(coords, fill=BLACK, width=3, joint="curve")
    # 起点空心点，终点实心点
    sx, sy = coords[0]
    ex, ey = coords[-1]
    draw.ellipse((sx - 4, sy - 4, sx + 4, sy + 4), fill=WHITE, outline=BLACK, width=2)
    draw.ellipse((ex - 5, ey - 5, ex + 5, ey + 5), fill=BLACK)


def format_price(val: Optional[float], vs: str = "usd") -> str:
    if val is None:
        return "--"
    sym = "$" if vs.lower() == "usd" else ""
    if val >= 1000:
        return f"{sym}{val:,.0f}"
    if val >= 10:
        return f"{sym}{val:,.2f}"
    return f"{sym}{val:,.3f}"


# ---------------------------------------------------------------------------
# 主画布渲染（四段式 1072×1448）
# ---------------------------------------------------------------------------

def render_dashboard(
    cfg: Dict[str, Any],
    output_path: Path,
    offline: bool = False,
    seed: Optional[int] = None,
) -> Path:
    disp = cfg.get("display", {})
    width = int(disp.get("width", 1072))
    height = int(disp.get("height", 1448))
    tz_name = str(disp.get("timezone", "Asia/Shanghai"))
    timeout = int((cfg.get("network") or {}).get("timeout_sec", 10))
    modules = cfg.get("modules", {})

    now = get_now(tz_name)
    reg_font = resolve_font_file("regular", disp)
    bold_font = resolve_font_file("bold", disp)
    fonts = FontBook(reg_font, bold_font)

    # 采集各模块数据
    health: List[str] = []

    w_cfg = modules.get("weather", {})
    weather = fetch_weather(w_cfg, timeout, offline) if w_cfg.get("enabled", True) else None
    if weather is not None:
        health.append("天气✓" if weather.ok else "天气!")

    c_cfg = modules.get("crypto", {})
    coins: List[CoinData] = []
    sentiment: Optional[MarketSentiment] = None
    if c_cfg.get("enabled", True):
        coins = fetch_crypto(c_cfg, timeout, offline)
        sentiment = fetch_sentiment(c_cfg, timeout, offline)
        health.append("行情✓" if any(c.ok for c in coins) else "行情!")
        if c_cfg.get("show_fear_greed", True):
            health.append("情绪✓" if sentiment.fng_ok else "情绪!")
        if c_cfg.get("show_funding_rate", True):
            health.append("费率✓" if sentiment.funding_ok else "费率!")
        if c_cfg.get("show_ma200_rv14", True):
            health.append("趋势✓" if sentiment.trend_ok else "趋势!")
        if c_cfg.get("show_breadth", True):
            health.append("广度✓" if sentiment.breadth_ok else "广度!")

    n_cfg = modules.get("news", {})
    news_items: List[NewsItem] = []
    news_ok = False
    if n_cfg.get("enabled", True):
        news_items, news_ok = fetch_news(n_cfg, timeout, offline)
        health.append("资讯✓" if news_ok else "资讯!")

    q_cfg = modules.get("quote", {})
    quote = fetch_quote(q_cfg, seed=seed) if q_cfg.get("enabled", True) else None
    if quote is not None:
        health.append("书摘✓" if quote.ok else "书摘!")

    # 创建 8-bit 灰度纯白画布
    img = Image.new("L", (width, height), WHITE)
    draw = ImageDraw.Draw(img)

    margin = 48
    cw = width - margin * 2  # 976px

    # ------------------------------------------------------------------
    # 1. 顶部栏（0 ~ 292px，约 20%）— 日期、星期、农历节气 + 天气
    # ------------------------------------------------------------------
    draw.rectangle((margin, 32, width - margin, 38), fill=BLACK)

    f_eyebrow = fonts.get(20, bold=True)
    f_date_big = fonts.get(96, bold=True)
    f_week = fonts.get(32, bold=True)
    f_lunar = fonts.get(26, bold=False)

    draw.text((margin, 52), "DAILY EDITION · 墨水屏看板", font=f_eyebrow, fill=GRAY_TEXT)

    date_str = now.strftime("%m.%d")
    weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    week_str = weekdays[now.weekday()]
    lunar_str = format_lunar(now)

    draw.text((margin, 82), date_str, font=f_date_big, fill=BLACK)
    dw, _ = measure_text(draw, date_str, f_date_big)
    draw.text((margin + dw + 20, 102), now.strftime("%Y"), font=fonts.get(28, bold=False), fill=GRAY_TEXT)
    draw.text((margin + dw + 20, 138), week_str, font=f_week, fill=BLACK)

    if lunar_str:
        draw.text((margin, 206), lunar_str, font=f_lunar, fill=DARK_GRAY)
    else:
        draw.text((margin, 206), f"{now.year} 年 {now.month} 月 {now.day} 日", font=f_lunar, fill=DARK_GRAY)

    # 右侧天气区
    if weather is not None:
        rx = width - margin
        icon_size = 104
        draw_weather_icon(draw, rx - 210, 128, icon_size, weather.weather_code)

        temp_text = f"{round(weather.temp)}°" if weather.temp is not None else "--°"
        f_temp = fonts.get(88, bold=True)
        tw, _ = measure_text(draw, temp_text, f_temp)
        draw.text((rx - tw, 82), temp_text, font=f_temp, fill=BLACK)

        detail_parts = [weather.city, weather.condition]
        if weather.temp_min is not None and weather.temp_max is not None:
            detail_parts.append(f"{round(weather.temp_min)}°/{round(weather.temp_max)}°")
        if weather.precip_prob is not None:
            detail_parts.append(f"降水{weather.precip_prob}%")
        detail_str = " · ".join(detail_parts)
        f_wdet = fonts.get(24, bold=False)
        det_w, _ = measure_text(draw, detail_str, f_wdet)
        draw.text((rx - det_w, 208), detail_str, font=f_wdet, fill=DARK_GRAY)

    # 顶部分隔线
    y_cursor = 278
    draw.line((margin, y_cursor, width - margin, y_cursor), fill=BLACK, width=3)

    # ------------------------------------------------------------------
    # 2. 中上区（278 ~ 738px，约 32%）— OKX 核心行情 + 2行市场温度计
    # ------------------------------------------------------------------
    sec_y = y_cursor + 18
    draw.text((margin, sec_y), "加密核心行情", font=fonts.get(28, bold=True), fill=BLACK)
    vs_currency = str(c_cfg.get("vs_currency", "usd")).upper()
    sub_hint = f"{vs_currency} · OKX 公开行情 · 7日走势"
    sh_w, _ = measure_text(draw, sub_hint, fonts.get(18, bold=False))
    draw.text((width - margin - sh_w, sec_y + 8), sub_hint, font=fonts.get(18, bold=False), fill=GRAY_TEXT)

    row_y = sec_y + 48
    row_h = 74
    for idx, coin in enumerate(coins[:3]):
        # 左侧币种
        draw.text((margin, row_y + 2), coin.symbol, font=fonts.get(34, bold=True), fill=BLACK)
        draw.text((margin, row_y + 43), coin.name, font=fonts.get(18, bold=False), fill=GRAY_TEXT)

        # 中间价格与涨跌幅徽章
        price_str = format_price(coin.price, vs_currency)
        f_price = fonts.get(35, bold=True)
        draw.text((margin + 178, row_y - 2), price_str, font=f_price, fill=BLACK)

        if coin.change_24h is not None:
            is_up = coin.change_24h >= 0
            badge_text = f"{'▲ +' if is_up else '▼ '}{coin.change_24h:.2f}%"
            f_badge = fonts.get(19, bold=True)
            bb = draw.textbbox((0, 0), badge_text, font=f_badge)
            bw, bh = int(bb[2] - bb[0]), int(bb[3] - bb[1])
            bx0, by0 = margin + 178, row_y + 42
            bx1, by1 = bx0 + bw + 16, by0 + 26
            tx_b = bx0 + 8 - bb[0]
            ty_b = by0 + (26 - bh) // 2 - bb[1]
            if is_up:
                draw.rounded_rectangle((bx0, by0, bx1, by1), radius=5, fill=BLACK)
                draw.text((tx_b, ty_b), badge_text, font=f_badge, fill=WHITE)
            else:
                draw.rounded_rectangle((bx0, by0, bx1, by1), radius=5, fill=WHITE, outline=BLACK, width=2)
                draw.text((tx_b, ty_b), badge_text, font=f_badge, fill=BLACK)
        else:
            draw.text((margin + 178, row_y + 44), "暂无涨跌", font=fonts.get(18, bold=False), fill=GRAY_TEXT)

        # 右侧 7D Sparkline
        sp_x0 = width - margin - 330
        sp_x1 = width - margin
        draw_sparkline(draw, (sp_x0, row_y + 4, sp_x1, row_y + 46), coin.sparkline)
        if coin.sparkline and len(coin.sparkline) >= 2:
            lo_s = format_price(min(coin.sparkline), vs_currency)
            hi_s = format_price(max(coin.sparkline), vs_currency)
            rng_txt = f"低 {lo_s}  高 {hi_s}"
            rw, _ = measure_text(draw, rng_txt, fonts.get(17, bold=False))
            draw.text((sp_x1 - rw, row_y + 49), rng_txt, font=fonts.get(17, bold=False), fill=GRAY_TEXT)

        row_y += row_h
        if idx < min(len(coins), 3) - 1:
            draw.line((margin, row_y + 2, width - margin, row_y + 2), fill=BORDER_SUBTLE, width=2)
            row_y += 10

    # 紧凑 2 行市场温度计面板（年化资金费率极端反白 + 恐慌贪婪 + BTC MA200/RV14 + Top10 广度）
    bar_y0 = 606
    bar_y1 = 716
    draw.rounded_rectangle((margin, bar_y0, width - margin, bar_y1), radius=8, fill=BG_SOFT, outline=BLACK, width=2)
    draw.line((margin + 18, bar_y0 + 55, width - margin - 18, bar_y0 + 55), fill=BORDER_SUBTLE, width=2)

    if sentiment is not None:
        ext_hi = float(c_cfg.get("funding_extreme_high_pct", 30.0))
        ext_lo = float(c_cfg.get("funding_extreme_low_pct", -15.0))

        # 第 1 行：BTC/ETH/SOL 永续资金费率年化（极端 >+30% 或 <-15% 黑底白字反白高亮）
        f_r1_lbl = fonts.get(20, bold=True)
        draw.text((margin + 20, bar_y0 + 16), "资金费率年化（8h×3×365）", font=f_r1_lbl, fill=DARK_GRAY)

        fx = margin + 336
        f_pill = fonts.get(21, bold=True)
        for sym in [str(c.get("symbol", "")) for c in (c_cfg.get("coins") or [])[:3]]:
            rate_8h = sentiment.funding_rates.get(sym)
            if rate_8h is None:
                ann_txt = f"{sym} --"
                is_ext = False
            else:
                ann_pct = rate_8h * 3.0 * 365.0 * 100.0
                ann_txt = f"{sym} {'+' if ann_pct >= 0 else ''}{ann_pct:.1f}%"
                is_ext = (ann_pct > ext_hi) or (ann_pct < ext_lo)

            bb = draw.textbbox((0, 0), ann_txt, font=f_pill)
            pw, ph = int(bb[2] - bb[0]), int(bb[3] - bb[1])
            px0, py0 = fx, bar_y0 + 11
            px1, py1 = px0 + pw + 26, py0 + 34
            tx_p = px0 + 13 - bb[0]
            ty_p = py0 + (34 - ph) // 2 - bb[1]
            if is_ext:
                draw.rounded_rectangle((px0, py0, px1, py1), radius=6, fill=BLACK)
                draw.text((tx_p, ty_p), ann_txt, font=f_pill, fill=WHITE)
            else:
                draw.rounded_rectangle((px0, py0, px1, py1), radius=6, fill=WHITE, outline=BLACK, width=2)
                draw.text((tx_p, ty_p), ann_txt, font=f_pill, fill=BLACK)
            fx = px1 + 18

        # 第 2 行：恐慌贪婪 | BTC vs MA200 & RV14 | Top 10 广度
        r2_y = bar_y0 + 70
        f_r2 = fonts.get(21, bold=True)
        fng_txt = f"恐慌贪婪 {sentiment.fng_value if sentiment.fng_value is not None else '--'} · {sentiment.fng_label}"
        draw.text((margin + 20, r2_y), fng_txt, font=f_r2, fill=BLACK)

        draw.line((margin + 258, bar_y0 + 66, margin + 258, bar_y1 - 10), fill=BLACK, width=2)

        ma_str = f"{'+' if sentiment.btc_ma200_dev_pct >= 0 else ''}{sentiment.btc_ma200_dev_pct:.1f}%" if sentiment.btc_ma200_dev_pct is not None else "--"
        rv_str = f"{sentiment.btc_rv14_pct:.0f}%" if sentiment.btc_rv14_pct is not None else "--"
        trend_txt = f"BTC vs MA200: {ma_str}  ·  RV14: {rv_str}"
        draw.text((margin + 280, r2_y), trend_txt, font=f_r2, fill=BLACK)

        draw.line((margin + 748, bar_y0 + 66, margin + 748, bar_y1 - 10), fill=BLACK, width=2)

        if sentiment.breadth_above is not None and sentiment.breadth_total is not None:
            br_txt = f"广度 {sentiment.breadth_above}/{sentiment.breadth_total} (MA30)"
        else:
            br_txt = "广度 --/10"
        brw, _ = measure_text(draw, br_txt, f_r2)
        draw.text((width - margin - 20 - brw, r2_y), br_txt, font=f_r2, fill=BLACK)

    # 中间分隔线
    y_cursor = 738
    draw.line((margin, y_cursor, width - margin, y_cursor), fill=BLACK, width=3)

    # ------------------------------------------------------------------
    # 3. 中下区（738 ~ 1134px，约 27%）— 每日 AI / 科技 3 条速览
    # ------------------------------------------------------------------
    sec_y = y_cursor + 20
    news_title = str(n_cfg.get("title", "AI · 科技速览"))
    draw.text((margin, sec_y), news_title, font=fonts.get(28, bold=True), fill=BLACK)
    top_tag = "TOP 3 · RSS"
    ttw, _ = measure_text(draw, top_tag, fonts.get(19, bold=False))
    draw.text((width - margin - ttw, sec_y + 7), top_tag, font=fonts.get(19, bold=False), fill=GRAY_TEXT)

    ny = sec_y + 56
    f_num = fonts.get(24, bold=True)
    f_src = fonts.get(20, bold=True)
    f_nt = fonts.get(26, bold=False)

    for idx, item in enumerate(news_items[:3]):
        # 黑色序号方块
        num_str = f"{idx + 1:02d}"
        draw.rounded_rectangle((margin, ny + 4, margin + 48, ny + 44), radius=6, fill=BLACK)
        bb = draw.textbbox((0, 0), num_str, font=f_num)
        nw, nh = int(bb[2] - bb[0]), int(bb[3] - bb[1])
        draw.text((margin + (48 - nw) // 2 - bb[0], ny + 4 + (40 - nh) // 2 - bb[1]), num_str, font=f_num, fill=WHITE)

        tx = margin + 68
        avail_w = cw - 68
        src_tag = f"[{item.source}]"
        draw.text((tx, ny + 2), src_tag, font=f_src, fill=GRAY_TEXT)
        stw, _ = measure_text(draw, src_tag + " ", f_src)

        if measure_text(draw, item.title, f_nt)[0] <= avail_w - stw:
            draw.text((tx + stw, ny - 1), item.title, font=f_nt, fill=BLACK)
            block_h = 84
        else:
            full_lines = wrap_text(draw, item.title, f_nt, avail_w, max_lines=2)
            for li, ln in enumerate(full_lines):
                draw.text((tx, ny + 28 + li * 34), ln, font=f_nt, fill=BLACK)
            block_h = 104

        ny += block_h
        if idx < min(len(news_items), 3) - 1:
            draw.line((tx, ny - 10, width - margin, ny - 10), fill=BORDER_SUBTLE, width=2)
            ny += 10

    # 下部分隔线
    y_cursor = 1138
    draw.line((margin, y_cursor, width - margin, y_cursor), fill=BLACK, width=3)

    # ------------------------------------------------------------------
    # 4. 底部区（1138 ~ 1386px，约 17%）— 个人读书划线随机卡片
    # ------------------------------------------------------------------
    if quote is not None:
        qy0 = y_cursor + 30
        # 左侧纯黑粗竖线
        draw.rectangle((margin, qy0, margin + 8, qy0 + 184), fill=BLACK)
        # 装饰大引号（独立左上角，不压正文）
        draw.text((margin + 24, qy0 - 22), "“", font=fonts.get(74, bold=True), fill=BLACK)

        q_font = fonts.get(29, bold=False)
        q_lines = wrap_text(draw, quote.text, q_font, cw - 116, max_lines=3)
        q_ty = qy0 + 16
        for ln in q_lines:
            draw.text((margin + 94, q_ty), ln, font=q_font, fill=BLACK)
            q_ty += 44

        book_str = f"—— 《{quote.book}》"
        f_book = fonts.get(23, bold=True)
        bw, _ = measure_text(draw, book_str, f_book)
        draw.text((width - margin - bw, qy0 + 148), book_str, font=f_book, fill=DARK_GRAY)

    # ------------------------------------------------------------------
    # 5. 最底状态行（1384 ~ 1448px，约 4%）
    # ------------------------------------------------------------------
    foot_y = 1386
    draw.line((margin, foot_y, width - margin, foot_y), fill=BLACK, width=2)
    f_foot = fonts.get(20, bold=False)
    ts_str = f"更新于 {now.strftime('%Y-%m-%d %H:%M')} CST"
    if offline:
        ts_str += "（离线预览）"
    draw.text((margin, foot_y + 18), ts_str, font=f_foot, fill=GRAY_TEXT)

    health_str = "  ".join(health)
    hw, _ = measure_text(draw, health_str, f_foot)
    draw.text((width - margin - hw, foot_y + 18), health_str, font=f_foot, fill=GRAY_TEXT)

    # 原子写入 PNG
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    img.save(str(tmp_path), format="PNG", optimize=True)
    tmp_path.replace(output_path)

    print(f"[render] 已生成 {output_path} ({width}x{height}, mode={img.mode}, size={output_path.stat().st_size} bytes)")
    return output_path


def write_pages_index(dist_dir: Path) -> None:
    index_html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Kindle Voyage Dashboard</title>
  <style>
    body { margin: 0; padding: 24px; background: #f2f2f2; font-family: system-ui, -apple-system, sans-serif; text-align: center; }
    img { max-width: 100%; width: 536px; height: auto; border: 2px solid #111; background: #fff; box-shadow: 0 8px 24px rgba(0,0,0,.08); }
    p { color: #444; font-size: 14px; }
    code { background: #e5e5e5; padding: 2px 6px; border-radius: 4px; }
  </style>
</head>
<body>
  <img src="dashboard.png" alt="Kindle Voyage 休眠屏保看板">
  <p>直链图片：<code>dashboard.png</code>（1072×1448 · 8-bit 灰度 PNG）</p>
</body>
</html>
"""
    (dist_dir / "index.html").write_text(index_html, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Render Kindle Voyage E-Ink Dashboard PNG")
    parser.add_argument("--config", default=str(BASE_DIR / "config.yaml"), help="配置文件路径")
    parser.add_argument("--output", default="", help="输出 PNG 路径")
    parser.add_argument("--preview", action="store_true", help="生成 preview_dashboard.png 预览图")
    parser.add_argument("--offline", action="store_true", help="离线占位数据预览")
    parser.add_argument("--seed", type=int, default=None, help="书摘随机种子（可选）")
    parser.add_argument("--write-index", action="store_true", help="同时生成 GitHub Pages index.html")
    args = parser.parse_args()

    cfg = load_config(Path(args.config))
    if args.preview:
        out_path = BASE_DIR / "preview_dashboard.png"
    elif args.output:
        out_path = Path(args.output)
        if not out_path.is_absolute():
            out_path = BASE_DIR / out_path
    else:
        out_path = BASE_DIR / "dist" / "dashboard.png"

    render_dashboard(cfg, out_path, offline=args.offline, seed=args.seed)
    if args.write_index:
        write_pages_index(out_path.parent)
    return 0


if __name__ == "__main__":
    sys.exit(main())
