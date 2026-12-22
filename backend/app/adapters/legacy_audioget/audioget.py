#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audioget — 多平台有声书检索下载工具（喜马拉雅 + SqMusic酷我源 + QQ音乐qqvip源）

零第三方依赖（纯标准库），macOS / Linux(NAS) 通用。

功能：
  search    跨源搜索有声书专辑
  episodes  列出专辑全部剧集
  download  按元数据清单下载整张专辑，逐轮对账补漏直到齐全

喜马拉雅链路（参考 sld272/Ximalaya-Downloader-Next，AGPL-3.0，算法致谢）：
  专辑曲目列表：/revision/album/getTracksList（非 v1，免签名匿名可翻页）
  单曲播放信息：/mobile-playpage/track/v3/baseInfo/{ts}，需 xm-sign 请求头
  xm-sign：device_info -> JSON -> zlib -> AES-128-ECB(hdaa 上报) -> cadd&&sid
  播放地址：urlsafe-b64 密文 -> S-Box 置换 -> 双轮 XOR -> 明文 URL
  免费内容匿名可下；VIP/已购需在配置里填浏览器登录后的 `1&_token` cookie。

酷我链路（经 NAS 上的 SqMusic）：
  searchAlbum -> albumInfoById -> getDownloadUrl(KW_MP3_320) 拿直链自己下载，
  完全绕开 SqMusic 的下载队列（单一下载目录、tag 写入 bug、任务不稳定）。

QQ音乐链路（qqvip，2026-12-02）：
  SqMusic 自带的 qqvip 取链对有声书一律返回空（它硬要账号最高档 FLAC、不降级，
  且专辑曲目写死只取前 100），所以这里借 SqMusic 里已登录的 qqvip 凭据
  （配置项 plug.qqvip.cookie 的 musicid/musickey/loginType）直接调 QQ 官方
  musicu.fcg：GetAlbumSongList 翻页拿全曲目（公开），UrlGetVkey 取直链
  （凭据放请求体 comm，实测免签名）；字节数与曲库登记逐字节比对防试听片段。

对账机制：专辑目录落一个 .manifest.json，记录期望集数与每集状态；
download 每轮结束做 缺集检测，只补缺失集，循环直到齐全或达到最大轮数。
"""
import argparse
import base64
import json
import os
import random
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
import zlib

# ---------------------------------------------------------------- 基础 HTTP

UA_XIMA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
CTX = ssl.create_default_context()


def http_get(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as resp:
        return resp.read()


def http_get_json(url, headers=None, timeout=20):
    return json.loads(http_get(url, headers, timeout).decode("utf-8", "ignore"))


def http_post(url, data, headers=None, timeout=20):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as resp:
        return resp.read()


def download_to_file(url, dest, headers=None, timeout=60):
    """流式下载到 dest（先写 .part 再改名），返回实际字节数。"""
    req = urllib.request.Request(url, headers=headers or {})
    tmp = dest + ".part"
    n = 0
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as resp, open(tmp, "wb") as f:
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            n += len(chunk)
    os.replace(tmp, dest)
    return n


# ---------------------------------------------------------------- 纯 Python AES-128-ECB

def _xtime(a):
    a <<= 1
    return (a ^ 0x1B) & 0xFF if a & 0x100 else a


def _gmul(a, b):
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        a = _xtime(a)
        b >>= 1
    return p


def _build_sbox():
    # 用生成元 3 的对数表构造乘法逆元 + 仿射变换，避免手抄 256 项 S 盒出错
    log, alog = [0] * 256, [0] * 256
    x = 1
    for i in range(255):
        log[x], alog[i] = i, x
        x ^= _xtime(x)          # x *= 3
    sbox = [0] * 256
    for i in range(256):
        # 逆元：alog[(255 - log[i]) % 255]，对 255 取模防止 alog[255] 越界取 0
        b = alog[(255 - log[i]) % 255] if i else 0
        s = b
        for _ in range(4):
            b = ((b << 1) | (b >> 7)) & 0xFF
            s ^= b
        sbox[i] = s ^ 0x63
    return sbox


_SBOX = _build_sbox()
_INV_SBOX = [0] * 256
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i
_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]


class AES128ECB:
    def __init__(self, key):
        assert len(key) == 16
        self._rk = self._expand(key)

    @staticmethod
    def _expand(key):
        w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
        for i in range(4, 44):
            t = list(w[i - 1])
            if i % 4 == 0:
                t = t[1:] + t[:1]
                t = [_SBOX[b] for b in t]
                t[0] ^= _RCON[i // 4 - 1]
            w.append([w[i - 4][j] ^ t[j] for j in range(4)])
        return [sum((w[4 * r + c] for c in range(4)), []) for r in range(11)]

    def encrypt_block(self, b):
        s = [b[i] ^ self._rk[0][i] for i in range(16)]
        for rnd in range(1, 10):
            s = [_SBOX[v] for v in s]
            s = self._shift(s)
            s = self._mix(s)
            s = [s[i] ^ self._rk[rnd][i] for i in range(16)]
        s = [_SBOX[v] for v in s]
        s = self._shift(s)
        return [s[i] ^ self._rk[10][i] for i in range(16)]

    def decrypt_block(self, b):
        s = [b[i] ^ self._rk[10][i] for i in range(16)]
        for rnd in range(9, 0, -1):
            s = self._inv_shift(s)
            s = [_INV_SBOX[v] for v in s]
            s = [s[i] ^ self._rk[rnd][i] for i in range(16)]
            s = self._inv_mix(s)
        s = self._inv_shift(s)
        s = [_INV_SBOX[v] for v in s]
        return [s[i] ^ self._rk[0][i] for i in range(16)]

    @staticmethod
    def _shift(s):
        # 列主序状态，ShiftRows：第 r 行左移 r
        o = list(s)
        for r in range(1, 4):
            row = [s[r + 4 * c] for c in range(4)]
            o[r + 0::4] = row[r:] + row[:r]
        return o

    @staticmethod
    def _inv_shift(s):
        o = list(s)
        for r in range(1, 4):
            row = [s[r + 4 * c] for c in range(4)]
            o[r + 0::4] = row[-r:] + row[:-r]
        return o

    @staticmethod
    def _mix(s):
        o = [0] * 16
        for c in range(4):
            a = s[4 * c:4 * c + 4]
            o[4 * c + 0] = _gmul(a[0], 2) ^ _gmul(a[1], 3) ^ a[2] ^ a[3]
            o[4 * c + 1] = a[0] ^ _gmul(a[1], 2) ^ _gmul(a[2], 3) ^ a[3]
            o[4 * c + 2] = a[0] ^ a[1] ^ _gmul(a[2], 2) ^ _gmul(a[3], 3)
            o[4 * c + 3] = _gmul(a[0], 3) ^ a[1] ^ a[2] ^ _gmul(a[3], 2)
        return o

    @staticmethod
    def _inv_mix(s):
        o = [0] * 16
        for c in range(4):
            a = s[4 * c:4 * c + 4]
            o[4 * c + 0] = _gmul(a[0], 14) ^ _gmul(a[1], 11) ^ _gmul(a[2], 13) ^ _gmul(a[3], 9)
            o[4 * c + 1] = _gmul(a[0], 9) ^ _gmul(a[1], 14) ^ _gmul(a[2], 11) ^ _gmul(a[3], 13)
            o[4 * c + 2] = _gmul(a[0], 13) ^ _gmul(a[1], 9) ^ _gmul(a[2], 14) ^ _gmul(a[3], 11)
            o[4 * c + 3] = _gmul(a[0], 11) ^ _gmul(a[1], 13) ^ _gmul(a[2], 9) ^ _gmul(a[3], 14)
        return o


def pkcs7_pad(data):
    n = 16 - len(data) % 16
    return data + bytes([n]) * n


def pkcs7_unpad(data):
    return data[:-data[-1]]


def aes_ecb_encrypt(key, data):
    aes = AES128ECB(key)
    out = bytearray()
    data = pkcs7_pad(data)
    for i in range(0, len(data), 16):
        out += bytes(aes.encrypt_block(list(data[i:i + 16])))
    return bytes(out)


def aes_ecb_decrypt(key, data):
    aes = AES128ECB(key)
    out = bytearray()
    for i in range(0, len(data), 16):
        out += bytes(aes.decrypt_block(list(data[i:i + 16])))
    return pkcs7_unpad(bytes(out))


# ---------------------------------------------------------------- 喜马拉雅源

XIMA_SIGN_KEY = b"m9ZtRrz:qujT8@da"          # du_web_sdk _getDeviceKey(0)
HDAA_REPORT_URL = "https://hdaa.shuzilm.cn/report?v=1.2.0&e=1&c=1&r={uuid}"
# 音频 URL 解密参数（来自 Ximalaya-Downloader-Next platform.py）
PERM_TABLE = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "perm_table.json"))) \
    if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "perm_table.json")) else None
XOR_KEY = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "xor_key.json"))) \
    if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "xor_key.json")) else None
DEVICE_INFO_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "device_info_default.json")

RELAY_XIMA = "https://orz.icic.icu/api/xima/api.php"


def xm_sign(device_info):
    """生成 xm-sign：指纹 -> 压缩 -> AES-ECB -> hdaa 上报 -> cadd&&sid"""
    info = dict(device_info)
    info["Zf5"] = int(time.time() * 1000)
    # 对齐 easy-sign object_to_json(indent=0)：json.dumps indent=0 会插入换行，
    # 服务端（数划算）校验的正是这种形态，不能用紧凑序列化
    payload = json.dumps(info, indent=0, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    # JS 侧 quote->percent-decode 往返等价于直接取 UTF-8 字节
    body = aes_ecb_encrypt(XIMA_SIGN_KEY, zlib.compress(payload))
    url = HDAA_REPORT_URL.format(uuid=str(uuid.uuid4()))
    resp = http_post(url, body, headers={
        "Content-Type": "application/octet-stream",
        "User-Agent": UA_XIMA,
    }, timeout=15)
    obj = json.loads(aes_ecb_decrypt(XIMA_SIGN_KEY, base64.b64decode(resp)))
    cadd, sid = str(obj.get("cadd") or ""), str(obj.get("sid") or "")
    if not cadd or not sid:
        raise RuntimeError(f"hdaa 上报响应缺少 cadd/sid: {obj}")
    return f"{cadd}&&{sid}"


def decode_play_url(enc):
    """www2 设备类型的音频 URL 解密"""
    if enc.startswith("http"):
        return enc
    cleaned = enc.replace("_", "/").replace("-", "+")
    cleaned += "=" * (-len(cleaned) % 4)
    decoded = bytearray(base64.b64decode(cleaned))
    iv, body = decoded[-16:], decoded[:-16]
    for i in range(len(body)):
        body[i] = PERM_TABLE[body[i]]
    for i in range(0, len(body), 16):
        for j in range(min(16, len(body) - i)):
            body[i + j] ^= iv[j]
    for i in range(0, len(body), 32):
        for j in range(min(32, len(body) - i)):
            body[i + j] ^= XOR_KEY[j]
    return body.decode("utf-8", "replace")


class XimalayaSource:
    name = "xima"

    def __init__(self, cfg):
        self.cookie = (cfg.get("ximalaya") or {}).get("cookie", "").strip()
        with open(DEVICE_INFO_PATH, "r", encoding="utf-8") as f:
            self.device_info = json.load(f)

    def _base_headers(self, referer="https://www.ximalaya.com/"):
        h = {"User-Agent": UA_XIMA, "Accept": "application/json, text/plain, */*",
             "Referer": referer}
        if self.cookie:
            token = self.cookie
            if not token.startswith("1&_token="):
                token = "1&_token=" + token
            h["Cookie"] = token
        return h

    # -- 搜索：直连老端点，失败走下载器中转（免授权）--
    def search(self, kw, page=1):
        try:
            url = ("https://www.ximalaya.com/revision/search?core=album&kw="
                   + urllib.parse.quote(kw) + "&page=1&spellchecker=true&rows=20"
                   "&condition=relation&device=web")
            body = http_get_json(url, self._base_headers())
            docs = body["data"]["result"]["response"]["docs"]
            return [{"id": str(d["id"]), "title": d.get("title", ""),
                     "narrator": d.get("nickname", ""), "intro": (d.get("intro") or "")[:80],
                     "source": "喜马拉雅"} for d in docs[:15]]
        except Exception as e:
            print(f"  [直连搜索失败({e})，走中转...]", file=sys.stderr)
            body = http_get_json(f"{RELAY_XIMA}?action=search&key=x&machine_id=x&name="
                                 + urllib.parse.quote(kw) + "&page=1", {"User-Agent": UA_XIMA})
            return [{"id": str(d["albumId"]), "title": d.get("title", ""),
                     "narrator": d.get("Nickname", ""), "intro": (d.get("intro") or "")[:80],
                     "source": "喜马拉雅(中转)"} for d in (body.get("data") or [])[:15]]

    # -- 曲目清单：非 v1 免签名接口，30条/页 --
    def episodes(self, album_id):
        out, page = [], 1
        while True:
            body = http_get_json(
                f"https://www.ximalaya.com/revision/album/getTracksList?"
                f"albumId={album_id}&pageNum={page}&pageSize=30",
                self._base_headers(referer=f"https://www.ximalaya.com/album/{album_id}"))
            if body.get("ret") != 200:
                raise RuntimeError(f"getTracksList ret={body.get('ret')} {body.get('msg')}")
            data = body.get("data") or {}
            tracks = data.get("tracks") or []
            if not tracks:
                break
            for t in tracks:
                out.append({"id": str(t.get("trackId") or t.get("id")),
                            "index": t.get("index") or len(out) + 1,
                            "title": t.get("title", ""), "is_paid": bool(t.get("isPaid"))})
            total = data.get("trackTotalCount") or 0
            if len(out) >= total or len(tracks) < 30:
                break
            page += 1
            time.sleep(0.3)
        try:
            detail = http_get_json(f"https://www.ximalaya.com/revision/album?albumId={album_id}",
                                   self._base_headers())
            self.last_album_title = (((detail.get("data") or {}).get("mainInfo") or {}).get("albumName")) or ""
        except Exception:
            self.last_album_title = ""
        return out

    # -- 单集直链：baseInfo + xm-sign --
    def track_url(self, track_id):
        sign = xm_sign(self.device_info)
        ts = int(time.time() * 1000)
        url = f"https://www.ximalaya.com/mobile-playpage/track/v3/baseInfo/{ts}"
        h = self._base_headers(referer=f"https://www.ximalaya.com/sound/{track_id}")
        h.update({"Origin": "https://www.ximalaya.com", "xm-sign": sign,
                  "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors",
                  "Sec-Fetch-Site": "same-origin"})
        body = http_get_json(url + f"?device=www2&trackId={track_id}&trackQualityLevel=1", h)
        ret = body.get("ret")
        if ret not in (0, 200):
            raise RuntimeError(f"baseInfo ret={ret} msg={body.get('msg')}"
                               + ("（VIP/付费内容需要配置 ximalaya.cookie）" if ret in (1001,) else ""))
        info = (body.get("data") or {}).get("trackInfo") or body.get("trackInfo") or {}
        urls = []
        for it in info.get("playUrlList") or []:
            enc = it.get("url")
            if not enc:
                continue
            urls.append({"type": it.get("type", ""), "size": int(it.get("fileSize") or 0),
                         "url": decode_play_url(enc)})
        # 有损优先（t3g 靠后），同组挑体积最大（≈码率最高）
        lossy = [u for u in urls if u["type"] != "t3g"] or urls
        lossy.sort(key=lambda u: u["size"], reverse=True)
        if not lossy:
            raise RuntimeError("playUrlList 为空（可能无权限或已下架）")
        return lossy[0]


# ---------------------------------------------------------------- SqMusic 酷我源

class KwSource:
    name = "kw"

    def __init__(self, cfg):
        c = cfg.get("sqmusic") or {}
        self.base = c.get("base", "http://127.0.0.1:8098").rstrip("/")
        self.user = c.get("user", "")
        self.password = c.get("password", "")
        self._token = None

    def _login(self):
        body = json.dumps({"username": self.user, "password": self.password,
                           "device": "web"}).encode()
        req = urllib.request.Request(self.base + "/api/config/login", data=body,
                                     headers={"Content-Type": "application/json"})
        d = json.loads(urllib.request.urlopen(req, timeout=10, context=CTX).read())
        self._token = d["data"]["tokenValue"]
        return self._token

    def _get(self, path, **params):
        if not self._token:
            self._login()
        q = urllib.parse.urlencode(params)
        req = urllib.request.Request(f"{self.base}{path}?{q}",
                                     headers={"sqmusic": self._token})
        try:
            return json.loads(urllib.request.urlopen(req, timeout=25, context=CTX).read())
        except Exception:
            # token 过期等：重登一次再试
            self._login()
            req = urllib.request.Request(f"{self.base}{path}?{q}",
                                         headers={"sqmusic": self._token})
            return json.loads(urllib.request.urlopen(req, timeout=25, context=CTX).read())

    def _post(self, path, obj):
        if not self._token:
            self._login()
        body = json.dumps(obj, ensure_ascii=False).encode()
        req = urllib.request.Request(self.base + path, data=body,
                                     headers={"sqmusic": self._token,
                                              "Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=30, context=CTX).read())

    def search(self, kw, page=1):
        d = self._get("/api/music/searchAlbum", plugName="kw", keyword=kw,
                      pageIndex=page, pageSize=15)
        recs = (d.get("data") or {}).get("records") or []
        return [{"id": str(r.get("albumid")), "title": r.get("albumName", ""),
                 "narrator": r.get("artistName", ""), "intro": "",
                 "source": "酷我(SqMusic)"} for r in recs]

    def episodes(self, album_id):
        d = self._get("/api/music/albumInfoById", id=album_id, plugName="kw")
        data = d.get("data") or {}
        self.last_album_title = data.get("albumName") or ""
        out = []
        for i, m in enumerate((data.get("musics") or []), 1):
            out.append({"id": str(m.get("id")), "index": i,
                        "title": m.get("name") or f"第{i}集", "is_paid": False})
        return out

    def track_url(self, track_id):
        d = self._post("/api/music/getDownloadUrl",
                       {"plugName": "kw", "id": str(track_id), "brType": "KW_MP3_320",
                        "brTypes": ["KW_MP3_320", "KW_MP3_128"]})
        if d.get("code") != 200:
            raise RuntimeError(f"getDownloadUrl: {d.get('msg')}")
        data = d.get("data")
        u = data.get("url") if isinstance(data, dict) else data
        # kw 插件无视请求码率、总返回库存最高质量（flac2000/ogg192/mp3 均有可能），
        # 按 URL 的 format$xx 提示识别实际格式，无损交给转码环节削掉
        ul = u.lower()
        fmt = "flac" if ("format$flac" in ul or ".flac" in ul) else \
              "ogg" if ("format$ogg" in ul or ".ogg" in ul) else \
              "mp3" if ("format$mp3" in ul or ".mp3" in ul) else "bin"
        return {"type": fmt, "size": 0, "url": u,
                "bit": data.get("bit", "") if isinstance(data, dict) else ""}


class LoginExpired(RuntimeError):
    """登录态失效：整轮立即中止，不消耗各集的重试次数"""


# ---------------------------------------------------------------- QQ音乐源（qqvip）

class QqvipSource(KwSource):
    name = "qqvip"
    QQ_API = "https://u.y.qq.com/cgi-bin/musicu.fcg"
    QQ_HEADERS = {"Content-Type": "application/json", "Referer": "https://y.qq.com",
                  "User-Agent": "QQ%E9%9F%B3%E4%B9%90/73222 CFNetwork/1406.0.3 Darwin/22.4.0"}
    QQ_SIP = "https://isure.stream.qqmusic.qq.com/"

    LINK_BATCH = 40        # 直链批量预取条数：接口原生支持数组，2594 集≈65 次请求而不是 2594 次
    LINK_TTL = 1800        # 预取的直链超过这个秒数还没用上就作废重取（防 vkey 过期）

    def __init__(self, cfg):
        super().__init__(cfg)
        self._cred_cache = None
        self._catalog = {}                 # songmid -> 曲库 songInfo（episodes() 填充）
        self._pending = []                 # 本轮待下载的 songmid（cmd_download 每轮经 plan() 告知）
        self._links = {}                   # songmid -> {"url":.., "t":..} / {"error":..}
        self._guid = uuid.uuid4().hex

    def _musicu(self, body):
        return json.loads(http_post(self.QQ_API, json.dumps(body).encode(), self.QQ_HEADERS, 25)
                          .decode("utf-8", "ignore"))

    def _cred(self):
        """借 SqMusic 已登录的 qqvip 凭据（SqMusic 负责自动续期，这里只读不落盘）"""
        if self._cred_cache:
            return self._cred_cache
        items = self._get("/api/config/getConfigList").get("data") or []
        raw = next((i.get("configValue") for i in items if i.get("configKey") == "plug.qqvip.cookie"), "") or ""
        try:
            ck = json.loads(raw) if raw else {}
        except ValueError:
            ck = {}
        cred = {k: str(ck.get(k) or "") for k in ("musicid", "musickey", "loginType")}
        if not cred["musicid"] or not cred["musickey"]:
            raise LoginExpired("SqMusic 里没有已登录的 qqvip：请先在 SqMusic 网页端登录 QQ音乐")
        self._cred_cache = cred
        return cred

    def search(self, kw, page=1):
        d = self._get("/api/music/searchAlbum", plugName="qqvip", keyword=kw,
                      pageIndex=page, pageSize=15)
        recs = (d.get("data") or {}).get("records") or []
        return [{"id": str(r.get("albumid")), "title": r.get("albumName", ""),
                 "narrator": r.get("artistName", ""), "intro": "",
                 "source": "QQ音乐(SqMusic)"} for r in recs]

    def episodes(self, album_id):
        # 曲目表公开免登录；SqMusic 的 albumInfoById 写死只取前 100，这里自己翻页
        songs, begin, total, pages = [], 0, 0, 0
        while pages < 60:
            r = self._musicu({
                "AlbumSongList": {"module": "music.musichallAlbum.AlbumSongList",
                                  "method": "GetAlbumSongList",
                                  "param": {"albumMid": album_id, "begin": begin, "num": 1000, "order": 2}},
                "comm": {"g_tk": 0, "uin": "", "format": "json", "ct": 6, "cv": 80600,
                         "platform": "wk_v17", "uid": ""}})
            data = (r.get("AlbumSongList") or {}).get("data") or {}
            lst = data.get("songList") or []
            total = int(data.get("totalNum") or total)
            songs.extend(s.get("songInfo") or {} for s in lst)
            begin += len(lst)
            pages += 1
            if not lst or (total and begin >= total):
                break
            time.sleep(0.8)
        self._catalog = {str(s["mid"]): s for s in songs if s.get("mid")}
        album_names = {(s.get("album") or {}).get("name") for s in songs}
        self.last_album_title = next((n for n in album_names if n), "")
        out = []
        for s in sorted(songs, key=lambda x: int(x.get("index_album") or 0)):
            out.append({"id": str(s.get("mid")), "index": int(s.get("index_album") or len(out) + 1),
                        "title": s.get("name") or s.get("title") or f"第{len(out) + 1}集",
                        "is_paid": (s.get("pay") or {}).get("pay_play") == 1})
        return out

    def plan(self, ids):
        """cmd_download 每轮开跑前告知待下载集：直链按这份清单批量预取，不把请求浪费在已下好的集上。
        只保留"本轮仍要下、且直链还没过期"的缓存；已下好的、报错的、过期的全部清掉。
        （2026-12-02 教训：旧版把过期缓存当成"没取过"，每批 40 个名额被早已下完的旧集占满，
        真正要下的那集反而取不到——96 集失败 + 每次失败白白发一次 40 首的取链请求）"""
        self._pending = [str(i) for i in ids]
        keep = set(self._pending)
        now = time.time()
        self._links = {k: v for k, v in self._links.items()
                       if k in keep and "url" in v and now - v["t"] <= self.LINK_TTL}

    def _fetch_links(self, ids):
        """一次 vkey 请求批量取多首直链，返回 songmid -> {"url":..} 或 {"error":..}"""
        cred = self._cred()
        files = []
        for mid in ids:
            f = (self._catalog.get(mid) or {}).get("file") or {}
            # 库里有 320 就拿 320（通常只有免费试听区有），否则 128；有声书曲目基本没有更高格式
            prefix = "M800" if f.get("size_320mp3") else "M500"
            files.append(f"{prefix}{mid}{mid}.mp3")
        r = self._musicu({
            "comm": {"cv": 13020508, "v": 13020508, "ct": "24", "tmeAppID": "qqmusic",
                     "format": "json", "inCharset": "utf-8", "outCharset": "utf-8",
                     "uid": "3931641530", "qq": cred["musicid"], "authst": cred["musickey"],
                     "tmeLoginType": cred["loginType"]},
            "music.vkey.GetVkey.UrlGetVkey": {
                "module": "music.vkey.GetVkey", "method": "UrlGetVkey",
                "param": {"filename": files, "guid": self._guid, "songmid": ids,
                          "songtype": [0] * len(ids), "uin": cred["musicid"],
                          "loginflag": 1, "platform": "20"}}})
        mod = r.get("music.vkey.GetVkey.UrlGetVkey") or {}
        code = mod.get("code")
        if code != 0:
            msg = str(mod.get("msg") or "")
            if code in (1000, -1000) or any(k in msg.lower() for k in ("登录", "login", "auth")):
                raise LoginExpired(f"QQ音乐登录态失效或被拒(code={code} {msg})：请在 SqMusic 重新登录 qqvip 后重跑")
            if any(k in msg.lower() for k in ("频繁", "freq", "risk", "限制")):
                raise RuntimeError(f"QQ 取链疑似风控 code={code} {msg}")
            raise RuntimeError(f"QQ 取链失败 code={code} {msg}")
        data = mod.get("data") or {}
        sip = (data.get("sip") or [self.QQ_SIP])[0]
        now = time.time()
        out = {}
        for mi in data.get("midurlinfo") or []:
            mid = str(mi.get("songmid") or "")
            purl = mi.get("purl") or ""
            out[mid] = ({"url": sip + purl, "t": now} if purl else
                        {"error": f"QQ 未给直链 result={mi.get('result')}（104003=库里无该格式或无权限）"})
        for mid in ids:
            out.setdefault(mid, {"error": "QQ 响应里没有这首的直链记录"})
        return out

    def track_url(self, track_id):
        track_id = str(track_id)
        if track_id not in self._catalog:
            raise RuntimeError(f"曲库里没有这首(id={track_id})，请重跑 episodes 刷新曲目表")
        cached = self._links.get(track_id)
        if cached and "url" in cached and time.time() - cached["t"] > self.LINK_TTL:
            self._links.pop(track_id, None)       # 直链放太久可能已过期，重取
            cached = None
        if cached is None:
            # 只从本轮待下清单里挑还没取过直链的，按清单顺序批量取；不在清单里（单独调用）就只取这一首
            pool = self._pending if track_id in self._pending else [track_id]
            batch = [i for i in pool if i not in self._links][:self.LINK_BATCH]
            self._links.update(self._fetch_links(batch))
            if track_id not in self._links:       # 护栏：批量结果里没它，就单独补取一次，绝不抛裸 KeyError
                self._links.update(self._fetch_links([track_id]))
        res = self._links[track_id]
        if "error" in res:
            raise RuntimeError(res["error"])      # 报错的留在缓存里本轮不再重复请求，下一轮 plan() 清掉重取
        f = (self._catalog.get(track_id) or {}).get("file") or {}
        return {"type": "mp3", "size": int(f.get("size_320mp3") or f.get("size_128mp3") or 0),
                "url": res["url"], "bit": "320" if f.get("size_320mp3") else "128"}

    def verify_file(self, path, info):
        """曲库登记了大小就要求逐字节一致——试听片段、截断下载都会在这里露馅"""
        if info.get("size") and os.path.getsize(path) != info["size"]:
            raise RuntimeError(f"字节数与曲库不符 got={os.path.getsize(path)} expect={info['size']}")


SOURCES = {"xima": XimalayaSource, "kw": KwSource, "qqvip": QqvipSource}


# ---------------------------------------------------------------- 配置

def load_config():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "audioget.config.json")
    cfg = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    else:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"sqmusic": {"base": "http://127.0.0.1:8098",
                                   "user": "admin", "password": "填你的密码"},
                       "ximalaya": {"cookie": ""},
                       "output_root": "./downloads"},
                      f, ensure_ascii=False, indent=2)
        print(f"已生成默认配置 {path}，请填好密码/cookie 后重试。", file=sys.stderr)
        sys.exit(2)
    return cfg


# ---------------------------------------------------------------- 清单与下载

def safe_name(s):
    return re.sub(r'[\\/:*?"<>|]+', "_", s).strip() or "untitled"


def album_dir(cfg, source, title, album_id):
    root = cfg.get("output_root", "./downloads")
    return os.path.join(root, f"{safe_name(title)}[{source}-{album_id}]")


MANIFEST = ".manifest.json"


def save_manifest(dirpath, m):
    m["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(os.path.join(dirpath, MANIFEST), "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)


def load_or_init_manifest(dirpath, source, album_id, title, episodes):
    path = os.path.join(dirpath, MANIFEST)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"source": source, "album_id": str(album_id), "title": title,
            "total": len(episodes),
            "episodes": [{"id": e["id"], "index": e["index"], "title": e["title"],
                          "file": None, "size": 0, "done": False, "attempts": 0}
                         for e in episodes]}


EXT_BY_TYPE = {"aac": ".m4a", "mp3": ".mp3", "t3g": ".t3g", "ogg": ".ogg"}


def probe_duration(path):
    """ffprobe 探测时长秒数；不可用返回 None"""
    ff = find_ffmpeg().replace("ffmpeg", "ffprobe") if find_ffmpeg() else None
    if not ff:
        return None
    r = subprocess.run([ff, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", path], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except Exception:
        return None


def fmt_dur(sec):
    if sec is None:
        return "?"
    return f"{int(sec//60)}分{int(sec%60):02d}秒"


def find_ffmpeg():
    from shutil import which
    for c in ("ffmpeg", "/usr/local/bin/ffmpeg", "/opt/homebrew/bin/ffmpeg", "/usr/bin/ffmpeg"):
        w = which(c) or (c if os.path.isfile(c) and os.access(c, os.X_OK) else None)
        if w:
            return w
    return None


def ffmpeg_transcode(src, kbps=64):
    """有 ffmpeg 就把非 mp3 转成 mp3（有声书 64k 足够），成功返回 True"""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return False
    dst = os.path.splitext(src)[0] + ".mp3"
    r = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", src,
                        "-codec:a", "libmp3lame", "-b:a", f"{kbps}k", dst],
                       capture_output=True)
    if r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
        os.remove(src)
        return True
    if os.path.exists(dst):
        os.remove(dst)
    return False


def shutil_which(cmd):
    from shutil import which
    return which(cmd) or (cmd if os.path.isfile(cmd) and os.access(cmd, os.X_OK) else None)


def fetch_episode(source, ep, dest_base, transcode, transcode_kbps=64):
    """下载单集；返回 (最终文件名, 字节数)。抛异常=失败。"""
    info = source.track_url(ep["id"])
    ext = EXT_BY_TYPE.get(info["type"], "." + (info["type"] or "bin"))
    dest = dest_base + ext
    got = download_to_file(info["url"], dest)
    if got < 1024:
        os.remove(dest)
        raise RuntimeError(f"文件过小({got}B)")
    if info.get("size") and abs(got - info["size"]) > info["size"] * 0.02:
        os.remove(dest)
        raise RuntimeError(f"大小校验失败 got={got} expect={info['size']}")
    verify = getattr(source, "verify_file", None)   # 源可提供更严的校验（qqvip 逐字节比对曲库）
    if verify:
        try:
            verify(dest, info)
        except Exception:
            os.remove(dest)
            raise
    sniffed = sniff_ext(dest)
    if sniffed and sniffed != os.path.splitext(dest)[1]:
        renamed = os.path.splitext(dest)[0] + sniffed
        os.replace(dest, renamed)
        dest = renamed
    final = dest
    if transcode and os.path.splitext(dest)[1] != ".mp3":
        # 自适应码率：源≥上限则压到上限；源低于上限则按源码率转格式，不再二次压缩
        src_kbps = None
        try:
            src_kbps = int(info.get("bit") or 0) or None
        except (TypeError, ValueError):
            src_kbps = None
        if not src_kbps:
            dur0 = probe_duration(dest)
            if dur0:
                src_kbps = max(8, round(got * 8 / dur0 / 1000))
        target = min(src_kbps, transcode_kbps) if src_kbps else transcode_kbps
        if ffmpeg_transcode(dest, kbps=target):
            final = os.path.splitext(dest)[0] + ".mp3"
    dur = probe_duration(final)
    return os.path.basename(final), (os.path.getsize(final) if os.path.exists(final) else got), dur


def sniff_ext(path):
    """按文件头嗅探真实音频格式（kw 有时请求 320 却给 FLAC）"""
    with open(path, "rb") as f:
        head = f.read(16)
    if head.startswith(b"OggS"):
        return ".ogg"
    if head.startswith(b"fLaC"):
        return ".flac"
    if head.startswith(b"ID3") or (len(head) > 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return ".mp3"
    if head[4:8] == b"ftyp":
        return ".m4a"
    return None


def cmd_download(cfg, args):
    source = SOURCES[args.src](cfg)
    episodes = source.episodes(args.album)
    if not episodes:
        print("未取到任何剧集", file=sys.stderr)
        return 1
    title = args.title or getattr(source, "last_album_title", "") or ""
    dirpath = args.dir or os.path.join(
        cfg.get("output_root", "./downloads"),
        f"{safe_name(title)}[{args.src}-{args.album}]" if title else f"{args.src}-{args.album}")
    os.makedirs(dirpath, exist_ok=True)
    m = load_or_init_manifest(dirpath, args.src, args.album, title, episodes)
    if args.episodes:
        want = parse_ep_span(args.episodes)
        m["episodes"] = [e for e in m["episodes"] if e["index"] in want]
        m["total"] = len(m["episodes"])
    # --skip 按集号永久排除（片花/主题曲/说明集等非正片）：从清单里剔除并记下，重跑时持续生效，
    # 且清单 total 同步收缩，所以"全部齐全"的判定仍然正确（不像 --episodes 那样有污染问题）
    if args.skip:
        skip = parse_ep_span(args.skip)
        dropped = [e for e in m["episodes"] if e["index"] in skip]
        m["episodes"] = [e for e in m["episodes"] if e["index"] not in skip]
        m["total"] = len(m["episodes"])
        m["skipped"] = sorted(set(m.get("skipped") or []) | skip)
        if dropped:
            print("已排除非正片: " + "；".join(f"#{e['index']} {e['title'][:20]}" for e in dropped), flush=True)
    elif m.get("skipped"):
        m["episodes"] = [e for e in m["episodes"] if e["index"] not in set(m["skipped"])]
        m["total"] = len(m["episodes"])
    save_manifest(dirpath, m)
    transcode = not args.no_transcode
    kbps = args.transcode_kbps
    if transcode and find_ffmpeg():
        print(f"策略：检测到 ffmpeg，非 MP3 转 MP3——源 ≥{kbps}k 压到 {kbps}k，源不足则保持原码率仅转格式（无损只作中转不进库）", flush=True)
    elif transcode:
        transcode = False
        print("策略：未检测到 ffmpeg，保留原始格式（装 ffmpeg 后自动启用转码）", flush=True)
    else:
        print("策略：已禁用转码，保留原始格式", flush=True)
    print(f"专辑《{title or args.album}》共 {m['total']} 集待管，输出目录：{dirpath}", flush=True)

    def reconcile_disk():
        """磁盘对账：清单标完成但文件没了的，重置为待下载"""
        fixed = 0
        for e in m["episodes"]:
            if e["done"]:
                p = os.path.join(dirpath, e["file"] or "")
                if not (e["file"] and os.path.exists(p) and os.path.getsize(p) > 4096):
                    e.update(done=False, file=None, size=0)
                    fixed += 1
        if fixed:
            print(f"[对账] 发现 {fixed} 集清单已标完成但文件缺失，重新下载")
        return fixed

    max_rounds = args.max_rounds
    risk_streak = 0          # 连续风控信号计数
    done_this_run = 0        # 本轮运行已完成集数（配合 --max-per-run 分批）
    jitter = not args.no_jitter
    for rnd in range(1, max_rounds + 1):
        reconcile_disk()
        todo = [e for e in m["episodes"]
                if not e["done"] and e["attempts"] < args.max_attempts]
        if not todo:
            break
        print(f"\n=== 第 {rnd} 轮：待下载 {len(todo)} 集 ===", flush=True)
        plan = getattr(source, "plan", None)     # 源可按待下清单批量预取直链（qqvip）
        if plan:
            plan([e["id"] for e in todo])
        ok = fail = risk = 0
        for i, e in enumerate(todo, 1):
            if args.max_per_run and done_this_run >= args.max_per_run:
                print(f"已达到单次运行上限 {args.max_per_run} 集，剩余交下次运行（防风控分批）", flush=True)
                break
            # 批次休息：每 batch 集小歇一次，模拟人的使用节奏
            if ok and args.batch and ok % args.batch == 0:
                pause = args.batch_pause * (1 + random.uniform(-0.2, 0.4))
                print(f"  … 已连续 {ok} 集，休息 {pause:.0f}s 避免节奏过密", flush=True)
                time.sleep(pause)
            base = os.path.join(dirpath, f"{e['index']:04d}_{safe_name(e['title'])}")
            # 断点判断：目标已存在且 >4KB 视作完成（改名后重跑的场景）
            existing = [f for f in os.listdir(dirpath)
                        if f.startswith(f"{e['index']:04d}_")
                        and not f.endswith(".part") and not f == MANIFEST]
            if existing and os.path.getsize(os.path.join(dirpath, existing[0])) > 4096:
                e.update(done=True, file=existing[0],
                         size=os.path.getsize(os.path.join(dirpath, existing[0])))
                ok += 1
                continue
            try:
                fname, size, dur = fetch_episode(source, e, base, transcode, kbps)
                e.update(done=True, file=fname, size=size, duration=dur, attempts=e["attempts"] + 1)
                ok += 1
                done_this_run += 1
                risk_streak = 0
                warn = f"  ⚠ 仅{fmt_dur(dur)}，疑似试听/短集!" if (args.min_duration and dur and dur < args.min_duration) else ""
                print(f"  [{i}/{len(todo)}] ✓ {e['index']:04d} {e['title'][:24]} ({size//1024}KB, {fmt_dur(dur)}){warn}", flush=True)
            except KeyboardInterrupt:
                print("\n用户中断", flush=True); save_manifest(dirpath, m); return 130
            except LoginExpired as ex:   # 登录态没了：继续跑只会白耗重试次数，整轮中止
                print(f"\n✗ {ex}", flush=True); save_manifest(dirpath, m); return 1
            except Exception as ex:
                e["attempts"] += 1
                fail += 1
                msg = str(ex)
                print(f"  [{i}/{len(todo)}] ✗ {e['index']:04d} {e['title'][:24]} : {msg}", flush=True)
                # 风控信号：连续命中则指数冷却，绝不硬刚
                if any(sig in msg for sig in ("1001", "3005", "系统繁忙", "频繁", "风控")):
                    risk += 1
                    risk_streak += 1
                    cooldown = min(120 * 2 ** (risk_streak - 1), 900)
                    print(f"  ⚠ 疑似风控（连续 {risk_streak} 次），冷却 {cooldown}s …", flush=True)
                    time.sleep(cooldown)
                else:
                    risk_streak = 0
            save_manifest(dirpath, m)
            time.sleep(args.sleep * (1 + random.uniform(-0.3, 0.6)) if jitter else args.sleep)
        missing = [e for e in m["episodes"] if not e["done"] and e["attempts"] < args.max_attempts]
        print(f"--- 本轮成功 {ok} 失败 {fail}（风控 {risk}），仍缺 {len(missing)} 集 ---", flush=True)
        if missing and rnd < max_rounds:
            wait = max(min(10 * rnd, 60), 120) if risk else min(10 * rnd, 60)
            print(f"    {wait}s 后自动重试缺失集{'（本轮有风控信号，拉长间隔）' if risk else ''}...", flush=True)
            time.sleep(wait)

    missing = [e for e in m["episodes"] if not e["done"]]
    done = len(m["episodes"]) - len(missing)
    if args.min_duration:
        short = [e for e in m["episodes"] if e.get("duration") and e["duration"] < args.min_duration]
        if short:
            print(f"⚠ 其中 {len(short)} 集时长不足 {args.min_duration}s（疑似试听/切割版），清单已标记，建议抽查")
    print(f"\n===== 完成：{done}/{m['total']} 集" + (f"，缺失 {len(missing)} 集 =====" if missing else "，全部齐全 ====="), flush=True)
    for e in missing[:20]:
        hint = "，重试耗尽需人工核查" if e["attempts"] >= args.max_attempts else ""
        print(f"  缺失: #{e['index']} {e['title']} (id={e['id']}, 尝试{e['attempts']}次{hint})")
    save_manifest(dirpath, m)
    return 0 if not missing else 1


def parse_ep_span(s):
    out = set()
    for part in s.split(","):
        if "-" in part:
            a, b = part.split("-")
            out.update(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return out


# ---------------------------------------------------------------- CLI

# ---------------------------------------------------------------- 扫码登录

def png_decode_gray(data):
    """极简 PNG 解码：返回 (宽, 高, 灰度二维列表)。支持 8bit 灰度/RGB/RGBA、非隔行。"""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "不是 PNG"
    pos, idat, meta = 8, b"", None
    while pos < len(data):
        import struct
        (length,), ctype = struct.unpack(">I", data[pos:pos+4]), data[pos+4:pos+8]
        chunk = data[pos+8:pos+8+length]
        if ctype == b"IHDR":
            import struct
            w, h, depth, ctype_i, comp, filt, inter = struct.unpack(">IIBBBBB", chunk)
            meta = (w, h, depth, ctype_i, inter)
        elif ctype == b"IDAT":
            idat += chunk
        elif ctype == b"IEND":
            break
        pos += 12 + length
    w, h, depth, ctype_i, inter = meta
    assert depth == 8 and inter == 0, f"暂不支持 depth={depth} interlace={inter}"
    raw = zlib.decompress(idat)
    ch = {0: 1, 2: 3, 4: 2, 6: 4}[ctype_i]
    stride = w * ch
    out, prev = [], bytearray(stride)
    p = 0
    for _row in range(h):
        f = raw[p]; p += 1
        line = bytearray(raw[p:p+stride]); p += stride
        if f == 1:
            for i in range(ch, stride):
                line[i] = (line[i] + line[i-ch]) & 0xFF
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif f == 3:
            for i in range(stride):
                a = line[i-ch] if i >= ch else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif f == 4:
            for i in range(stride):
                a = line[i-ch] if i >= ch else 0
                b = prev[i]
                c = prev[i-ch] if i >= ch else 0
                pa, pb, pc = abs(b-c), abs(a-c), abs(a+b-2*c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        prev = line
        row = []
        for x in range(w):
            px = line[x*ch:x*ch+ch]
            row.append(px[0] if ch < 3 else (px[0]*299 + px[1]*587 + px[2]*114) // 1000)
        out.append(row)
    return w, h, out


def render_qr_ascii(png_bytes):
    """PNG 二维码 → 终端 ASCII（半块字符）。自动试出网格粒度，按模块中心采样，抗非整除尺寸。"""
    w, h, gray = png_decode_gray(png_bytes)
    dark = [[gray[y][x] < 128 for x in range(w)] for y in range(h)]

    def sample(cx, cy):
        x, y = int(cx), int(cy)
        return dark[y][x] if (0 <= x < w and 0 <= y < h) else False

    # 网格粒度评分：好粒度下每个模块内部采样应高度一致（找像卡干净的那个 N）
    best = (-1.0, 0)
    for n in range(21, 65):
        agree = total = 0
        for gy in range(n):
            for gx in range(n):
                cx, cy = (gx + 0.5) * w / n, (gy + 0.5) * h / n
                ux, uy = w / n, h / n
                vals = [sample(cx+ox*ux, cy+oy*uy)
                        for ox, oy in ((-.15,-.15),(.15,-.15),(-.15,.15),(.15,.15),(0,0))]
                agree += max(vals.count(True), vals.count(False)); total += 5
        score = agree / total
        if score > best[0]:
            best = (score, n)
    _, n = best
    cell = [(sample((gx+.5)*w/n, (gy+.5)*h/n)) for gy in range(n) for gx in range(n)]
    lines = []
    pad = "　" * 2
    for gy in range(-2, n + 1, 2):
        line = pad
        for gx in range(-2, n + 1):
            def c(ix, iy):
                return cell[iy*n+ix] if (0 <= ix < n and 0 <= iy < n) else False
            top, bot = c(gx, gy), c(gx, gy+1)
            line += "█" if (top and bot) else "▀" if top else "▄" if bot else " "
        lines.append(line + pad)
    return "\n".join(lines)


def cmd_login(cfg, args):
    """喜马拉雅扫码登录：出二维码 → 用户 App 扫码确认 → 自动保存 1&_token"""
    import http.client
    login_headers = {"User-Agent": UA_XIMA, "Referer": "https://www.ximalaya.com/login"}
    # 1) 生成二维码
    gen = http_get_json("https://www.ximalaya.com/passport/qrcode/gen?level=L", login_headers)
    assert gen.get("ret") == 0, f"gen 失败: {gen}"
    qrid, img = gen["qrId"], gen["img"]
    png = http_get("https:" + img, {"User-Agent": UA_XIMA})
    qr_path = "/tmp/audioget_login_qr.png"
    with open(qr_path, "wb") as f:
        f.write(png)
    opened = False
    if sys.platform == "darwin":
        opened = subprocess.run(["open", qr_path], capture_output=True).returncode == 0
    elif shutil_which("xdg-open"):
        opened = subprocess.run(["xdg-open", qr_path], capture_output=True).returncode == 0
    if opened:
        print(f"二维码已在屏幕上打开（{qr_path}）。终端版兜底：")
    else:
        print(f"二维码已保存到 {qr_path}，请打开后扫描。终端版兜底：")
    print(render_qr_ascii(png))
    print(f"\n请打开喜马拉雅App → 扫一扫，扫描二维码并在手机上确认（5分钟内有效）", flush=True)
    # 2) 轮询
    cpath = os.path.join(os.path.dirname(os.path.abspath(__file__)), "audioget.config.json")
    deadline = time.time() + 300
    status_map = {1: "等待扫码"}
    while time.time() < deadline:
        req = urllib.request.Request(
            f"https://www.ximalaya.com/passport/qrcode/check/{qrid}", headers=login_headers)
        with urllib.request.urlopen(req, timeout=15, context=CTX) as resp:
            body = json.loads(resp.read().decode())
            set_cookies = resp.headers.get_all("Set-Cookie") or []
        st = body.get("status")
        if st == 1:
            pass
        else:
            token = None
            for c in set_cookies:
                if c.startswith("1&_token="):
                    token = c.split(";", 1)[0].split("=", 1)[1]
                    break
            if token:
                cfg.setdefault("ximalaya", {})["cookie"] = token
                with open(cpath, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=2)
                print(f"\n✓ 扫码成功，token 已保存到配置（status={st}）")
                return _check_token(cfg)
            print(f"\n状态变化 status={st} ret={body.get('ret')} msg={body.get('msg')}")
            print("Set-Cookie:", set_cookies[:3])
            print("完整响应:", body)
            if st in (3, -1, -2) or body.get("ret") != 0:   # 过期/拒绝等终态
                return 1
        time.sleep(2)
    print("超时未扫码，二维码已失效，请重跑 login", flush=True)
    return 1


def _check_token(cfg):
    """验证已存 token 是否真的能拿到 VIP 曲目播放地址"""
    try:
        src = XimalayaSource(cfg)
        info = src.track_url("891798236")
        print(f"token 验证有效 ✓（试取播放地址：{info['url'][:60]}...）")
        return 0
    except Exception as e:
        print(f"token 验证未通过：{e}")
        return 1


def cmd_auth(cfg, args):
    """保存/校验喜马拉雅登录 cookie（1&_token）"""
    cpath = os.path.join(os.path.dirname(os.path.abspath(__file__)), "audioget.config.json")
    if args.cookie:
        token = args.cookie.strip()
        if "1&_token=" in token:
            token = token.split("1&_token=")[1].split(";")[0]
        cfg.setdefault("ximalaya", {})["cookie"] = token
        with open(cpath, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        print("cookie 已保存")
    if args.check:
        token = (cfg.get("ximalaya") or {}).get("cookie", "").strip()
        if not token:
            print("未配置 cookie。获取方法：浏览器登录 ximalaya.com → F12 → 应用/Application → Cookie → 复制 1&_token 的值 → audioget auth --cookie '<值>'")
            return 2
        src = XimalayaSource(cfg)
        try:
            info = src.track_url("891798236")   # 凡人修仙传 VIP 集：能拿到播放地址即 token 有效
            print(f"token 有效 ✓（测试集播放地址：{info['url'][:60]}...）")
            return 0
        except Exception as e:
            print(f"token 无效或已过期 ✗：{e}")
            return 1
    return 0


def main():
    ap = argparse.ArgumentParser(description="多平台有声书检索下载工具")
    ap.add_argument("--config", help="配置文件路径（默认脚本目录 audioget.config.json）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("search", help="搜索专辑")
    p.add_argument("keyword")
    p.add_argument("--src", choices=["kw", "xima", "qqvip"], default="kw")
    p.add_argument("--page", type=int, default=1)

    p = sub.add_parser("episodes", help="列出专辑剧集")
    p.add_argument("album")
    p.add_argument("--src", choices=["kw", "xima", "qqvip"], default="kw")
    p.add_argument("--limit", type=int, default=20)

    p = sub.add_parser("download", help="下载专辑（含自动对账补漏）")
    p.add_argument("album")
    p.add_argument("--src", choices=["kw", "xima", "qqvip"], default="kw")
    p.add_argument("--dir", help="输出目录（默认 output_root/源-专辑ID）")
    p.add_argument("--title", help="专辑标题（用于目录命名，可选）")
    p.add_argument("--episodes", help="选集表达式，如 1-5,8")
    p.add_argument("--skip", help="按集号排除（片花/主题曲/说明集等非正片），如 1-4；写入清单后重跑持续生效")
    p.add_argument("--no-transcode", action="store_true", help="禁用转码（默认有 ffmpeg 就把非 MP3 转 64k CBR MP3）")
    p.add_argument("--transcode-kbps", type=int, default=320, help="转码码率上限（默认 320；源不足 320 时按源码率转，不二次压缩）")
    p.add_argument("--min-duration", type=int, default=180, help="集时长低于此秒数则告警疑似试听（0=关闭，默认180）")
    p.add_argument("--max-rounds", type=int, default=6, help="对账补漏最大轮数")
    p.add_argument("--sleep", type=float, default=1.0, help="集间隔基准秒（实际按 ±30~60%% 抖动）")
    p.add_argument("--no-jitter", action="store_true", help="关闭间隔抖动（不推荐）")
    p.add_argument("--batch", type=int, default=30, help="每下载 N 集休息一次")
    p.add_argument("--batch-pause", type=float, default=45, help="批次休息秒数")
    p.add_argument("--max-per-run", type=int, default=0, help="单次运行最多下载集数，0=不限（建议 cron 分批）")
    p.add_argument("--max-attempts", type=int, default=8, help="单集最大尝试次数，超过则本轮放弃并报告")

    p = sub.add_parser("login", help="喜马拉雅扫码登录（出二维码，App 扫码确认后自动保存 token）")

    p = sub.add_parser("auth", help="喜马拉雅登录 cookie：保存(--cookie)/校验(--check)")
    p.add_argument("--cookie", help="浏览器复制的 1&_token 值（或包含它的整段 cookie）")
    p.add_argument("--check", action="store_true", help="校验已存 token 是否有效")

    args = ap.parse_args()
    cfg = load_config()
    if args.cmd == "search":
        src = SOURCES[args.src](cfg)
        for r in src.search(args.keyword, args.page):
            print(f"[{r['source']}] {r['id']}  {r['title']}\n    演播: {r['narrator']}")
    elif args.cmd == "episodes":
        src = SOURCES[args.src](cfg)
        eps = src.episodes(args.album)
        print(f"共 {len(eps)} 集：")
        for e in eps[:args.limit]:
            flag = " 付费" if e["is_paid"] else ""
            print(f"  #{e['index']:04d} {e['title']}{flag}")
        if len(eps) > args.limit:
            print(f"  ...（其余 {len(eps)-args.limit} 集略）")
    elif args.cmd == "download":
        sys.exit(cmd_download(cfg, args))
    elif args.cmd == "auth":
        sys.exit(cmd_auth(cfg, args))
    elif args.cmd == "login":
        sys.exit(cmd_login(cfg, args))


if __name__ == "__main__":
    main()
