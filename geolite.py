#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GEOLite 0.1.0 — 一个文件，一条命令，把网站的 GEO 底子量出来。

零依赖（只用 Python 标准库）。
不需要 Docker、不需要 MySQL/Redis、不需要 composer、不需要审批流。

    python geolite.py example.com
    python geolite.py example.com --json
    python geolite.py example.com -o report.html
    python geolite.py --batch sites.txt

八维权重（与主流 GEO 工具可横向对照）：
    可发现性 15 / 可回答性 15 / 架构覆盖 10 / 权威信任 12
    实体清晰 12 / 证据引用 16 / 内容新鲜 8 / 结构化可提取 12
"""

import argparse
import json
import math
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

VERSION = "0.1.0"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
TIMEOUT = 12

WEIGHTS = {
    "access_discovery": 15,
    "answerability": 15,
    "architecture_coverage": 10,
    "authority_trust": 12,
    "entity_clarity": 12,
    "evidence_citation": 16,
    "freshness": 8,
    "structured_extractability": 12,
}
DIM_CN = {
    "access_discovery": "可发现性",
    "answerability": "可回答性",
    "architecture_coverage": "架构覆盖",
    "authority_trust": "权威与信任",
    "entity_clarity": "实体清晰度",
    "evidence_citation": "证据与引用",
    "freshness": "内容新鲜度",
    "structured_extractability": "结构化可提取",
}
ORDER = list(WEIGHTS.keys())

AI_BOTS = ["GPTBot", "ClaudeBot", "PerplexityBot", "Google-Extended", "CCBot", "Bytespider",
           "anthropic-ai", "OAI-SearchBot"]
SOCIAL_HOSTS = ["linkedin.com", "x.com", "twitter.com", "facebook.com", "instagram.com",
                "youtube.com", "weibo.com", "zhihu.com", "douyin.com", "github.com",
                "xiaohongshu.com", "bilibili.com", "tiktok.com", "wechat.com"]
AUTHORITY_HOSTS = ["gov.cn", "edu.cn", "wikipedia.org", "iso.org", "ansi.org", "ieee.org",
                   "cnki.net", "sciencedirect.com", "36kr.com", "huxiu.com", "jiemian.com",
                   "yiou.com", "tmtpost.com", "reuters.com", "bloomberg.com"]

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE


# --------------------------------------------------------------- 抓取

def fetch(url):
    """返回 {url, final_url, status, html, headers, ms, error}"""
    t0 = time.time()
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    out = {"url": url, "final_url": url, "status": 0, "html": "",
           "headers": {}, "ms": 0, "error": None}
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=CTX) as r:
            raw = r.read(3_000_000)
            ctype = r.headers.get("Content-Type", "")
            charset = "utf-8"
            m = re.search(r"charset=([\w-]+)", ctype, re.I)
            if m:
                charset = m.group(1)
            out["status"] = r.status
            out["final_url"] = r.geturl()
            out["headers"] = {k.lower(): v for k, v in r.headers.items()}
            out["html"] = decode(raw, charset)
    except urllib.error.HTTPError as e:
        out["status"] = e.code
        try:
            out["html"] = decode(e.read(3_000_000), "utf-8")
        except Exception:
            pass
        out["headers"] = {k.lower(): v for k, v in (e.headers or {}).items()}
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {str(e)[:120]}"
    out["ms"] = int((time.time() - t0) * 1000)
    return out


def decode(raw, charset):
    if isinstance(raw, str):
        return raw
    for cs in (charset, "utf-8", "gb18030"):
        try:
            return raw.decode(cs, errors="ignore")
        except Exception:
            continue
    return raw.decode("utf-8", errors="ignore")


def normalize(target):
    if not re.match(r"^https?://", target):
        target = "https://" + target
    return target.rstrip("/")


# --------------------------------------------------------------- 解析

class Extractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.metas = {}
        self.jsonld_raw = []
        self.h1, self.h2, self.h3 = [], [], []
        self.texts = []
        self.links = []
        self.imgs = 0
        self.paras = 0
        self.tables = 0
        self.lists = 0
        self._in_title = False
        self._in_jsonld = False
        self._skip = 0
        self._hlevel = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "script":
            if "ld+json" in (a.get("type") or ""):
                self._in_jsonld = True
                self.jsonld_raw.append("")
            else:
                self._skip += 1
        elif tag in ("style", "noscript", "template"):
            self._skip += 1
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or "").strip().lower()
            if key:
                self.metas[key] = (a.get("content") or "").strip()
        elif tag == "h1":
            self.h1.append(""); self._hlevel = 1
        elif tag == "h2":
            self.h2.append(""); self._hlevel = 2
        elif tag == "h3":
            self.h3.append(""); self._hlevel = 3
        elif tag == "a":
            href = (a.get("href") or "").strip()
            if href:
                self.links.append(href)
        elif tag == "img":
            self.imgs += 1
        elif tag == "p":
            self.paras += 1
        elif tag == "table":
            self.tables += 1
        elif tag in ("ul", "ol"):
            self.lists += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "script":
            if self._in_jsonld:
                self._in_jsonld = False
            elif self._skip:
                self._skip -= 1
        elif tag in ("style", "noscript", "template"):
            if self._skip:
                self._skip -= 1
        elif tag in ("h1", "h2", "h3"):
            self._hlevel = 0

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._in_jsonld:
            self.jsonld_raw[-1] += data
            return
        if self._skip:
            return
        if self._hlevel == 1 and self.h1:
            self.h1[-1] += data
        elif self._hlevel == 2 and self.h2:
            self.h2[-1] += data
        elif self._hlevel == 3 and self.h3:
            self.h3[-1] += data
        self.texts.append(data)


def parse_html(html):
    p = Extractor()
    try:
        p.feed(html)
        p.close()
    except Exception:
        pass
    text = re.sub(r"\s+", " ", " ".join(p.texts)).strip()
    types, ld_nodes = [], []
    for raw in p.jsonld_raw:
        try:
            data = json.loads(raw.strip())
        except Exception:
            continue
        nodes = data if isinstance(data, list) else [data]
        flat = []
        for n in nodes:
            if isinstance(n, dict) and isinstance(n.get("@graph"), list):
                flat.extend(n["@graph"])
            else:
                flat.append(n)
        for n in flat:
            if not isinstance(n, dict):
                continue
            ld_nodes.append(n)
            t = n.get("@type")
            if isinstance(t, str):
                types.append(t)
            elif isinstance(t, list):
                types.extend([x for x in t if isinstance(x, str)])
    return {
        "title": re.sub(r"\s+", " ", p.title).strip(),
        "desc": (p.metas.get("description") or p.metas.get("og:description") or "").strip(),
        "metas": p.metas,
        "h1": [re.sub(r"\s+", " ", x).strip() for x in p.h1 if x.strip()],
        "h2": [re.sub(r"\s+", " ", x).strip() for x in p.h2 if x.strip()],
        "h3": [re.sub(r"\s+", " ", x).strip() for x in p.h3 if x.strip()],
        "text": text,
        "links": p.links,
        "imgs": p.imgs,
        "paras": p.paras,
        "tables": p.tables,
        "lists": p.lists,
        "jsonld_types": types,
        "jsonld_nodes": ld_nodes,
    }


def host_of(url):
    try:
        return urllib.parse.urlparse(url).netloc.lower()
    except Exception:
        return ""


def host_matches(host, patterns):
    return any(host == x or host.endswith("." + x) for x in patterns)


# --------------------------------------------------------------- 站点级探测

def get_robots(base):
    r = fetch(base + "/robots.txt")
    body = r["html"] or ""
    if r["status"] != 200 or "<html" in body.lower():
        return {"exists": False, "raw": "", "blocked_bots": [], "sitemap": []}
    sitemaps = re.findall(r"[Ss]itemap:\s*(\S+)", body)
    return {"exists": True, "raw": body, "blocked_bots": blocked_bots(body), "sitemap": sitemaps}


def blocked_bots(robots):
    """粗略判断哪些 AI 爬虫被整站拒绝"""
    out = []
    blocks = re.split(r"\n(?=\s*[Uu]ser-[Aa]gent\s*:)", "\n" + robots)
    for b in blocks:
        m = re.search(r"[Uu]ser-[Aa]gent\s*:\s*(\S+)", b)
        if not m:
            continue
        ua = m.group(1).strip()
        if ua not in AI_BOTS and ua != "*":
            continue
        for line in b.splitlines():
            if re.match(r"\s*[Dd]isallow\s*:\s*/\s*$", line):
                out.append("*" if ua == "*" else ua)
                break
    return sorted(set(out))


def get_extra(base, path):
    r = fetch(base + path)
    ok = r["status"] == 200 and len(r["html"]) > 0 and "<html" not in r["html"][:200].lower()
    return ok, (r["html"] or "")[:20000]


# --------------------------------------------------------------- 打分


NEG_MARK = ("没有", "不到", "不全", "只有", "只提", "只覆盖", "缺", "停在", "偏短", "偏长", "偏薄",
            "拒绝", "失败", "孤岛", "不够", "找不到", "读不出", "几乎没有", "完全")


def pick_issue(ev):
    for e in reversed(ev):
        if any(m in e for m in NEG_MARK):
            return e
    return ev[-1] if ev else ""

def clamp(x):
    return max(0.0, min(100.0, round(x, 1)))


def brand_guess(page, host):
    for n in page["jsonld_nodes"]:
        if n.get("@type") in ("Organization", "Corporation", "LocalBusiness", "Brand", "WebSite"):
            name = n.get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()[:40]
    site = page["metas"].get("og:site_name")
    if site and site.strip():
        return site.strip()[:40]
    parts = [p.strip() for p in re.split(r"[|\-–—·_:：]+", page["title"] or "") if p.strip()]
    if parts:
        return max(parts, key=len)[:40]
    bits = host.split(".")
    return bits[-2] if len(bits) >= 2 else host


def score_site(base, home_res, page, robots, sitemap_ok, llms_ok, extra_pages):
    text = page["text"]
    host = host_of(home_res["final_url"] or base)
    brand = brand_guess(page, host)
    dims = {}

    # 1. 可发现性
    pts, ev = 0, []
    if home_res["status"] == 200:
        pts += 25
        ev.append(f"首页 HTTP {home_res['status']}，{home_res['ms']}ms，可抓取")
    else:
        ev.append(f"首页返回 {home_res['status'] or home_res['error']}，抓取失败")
    if robots["exists"]:
        pts += 15
        ev.append("robots.txt 存在")
        if robots["blocked_bots"]:
            if "*" in robots["blocked_bots"]:
                ev.append("robots.txt 全站 Disallow: /，AI 爬虫一律看不到")
            else:
                ev.append("robots.txt 拒绝了 " + "、".join(robots["blocked_bots"]))
        else:
            pts += 30
            ev.append("未屏蔽 GPTBot / ClaudeBot / PerplexityBot 等 AI 爬虫")
    else:
        ev.append("没有 robots.txt（不算错，但少了一个声明入口）")
        pts += 10
    if sitemap_ok:
        pts += 20
        ev.append("sitemap.xml 可访问，页面清单对机器可见")
    elif robots["sitemap"]:
        pts += 10
        ev.append("robots.txt 里声明了 sitemap，但文件本身抓不到")
    else:
        ev.append("没有 sitemap.xml")
    if llms_ok:
        pts += 15
        ev.append("有 llms.txt，直接告诉 AI 该读什么")
    else:
        ev.append("llms.txt 未提供（可选）")
    dims["access_discovery"] = (clamp(pts), ev)

    # 2. 可回答性
    pts, ev = 0, []
    if page["h1"]:
        pts += 15
        ev.append(f"有 {len(page['h1'])} 个 H1：「{page['h1'][0][:50]}」")
    else:
        ev.append("没有 H1，AI 找不到页面主题")
    dlen = len(page["desc"])
    if 50 <= dlen <= 220:
        pts += 20
        ev.append(f"描述 {dlen} 字，长度合适，可被直接引用")
    elif dlen:
        pts += 8
        ev.append(f"描述 {dlen} 字，偏{ '短' if dlen < 50 else '长'}")
    else:
        ev.append("没有 meta description")
    tlen = len(re.sub(r"\s", "", text))
    if tlen >= 1200:
        pts += 25
        ev.append(f"正文约 {tlen} 字，信息量足够")
    elif tlen >= 500:
        pts += 15
        ev.append(f"正文约 {tlen} 字，偏薄")
    else:
        pts += 5
        ev.append(f"正文只有约 {tlen} 字，几乎没有可抽取内容")
    faq = bool(re.search(r"(常见问题|FAQ|Q&A|问答)", text, re.I)) or text.count("？") >= 3
    if faq:
        pts += 20
        ev.append("出现问答结构，AI 可直接取答案")
    else:
        ev.append("没有问答/FAQ 结构")
    if re.search(r"(是什么|做什么|主营|专注于|提供|致力于)", text):
        pts += 20
        ev.append("开头有「是什么/做什么」的明确表述")
    else:
        ev.append("没有一句话说清「我是做什么的」")
    dims["answerability"] = (clamp(pts), ev)

    # 3. 架构覆盖
    pts, ev = 0, []
    internal = [l for l in page["links"] if not l.startswith("http") and not l.startswith("#")
                and not l.startswith("mailto") and not l.startswith("javascript")]
    if len(internal) >= 8:
        pts += 30
        ev.append(f"{len(internal)} 条站内链接，站点有骨架")
    elif len(internal) >= 3:
        pts += 18
        ev.append(f"只有 {len(internal)} 条站内链接")
    else:
        pts += 5
        ev.append("几乎没有站内链接，像单页孤岛")
    roles = []
    joined = " ".join(page["links"]).lower()
    for key, label in [("about", "关于"), ("contact", "联系"), ("product", "产品"),
                       ("service", "服务"), ("news", "新闻"), ("blog", "文章")]:
        if key in joined:
            roles.append(label)
    if len(roles) >= 3:
        pts += 35
        ev.append("覆盖栏目：" + "、".join(roles))
    elif roles:
        pts += 18
        ev.append("只覆盖：" + "、".join(roles))
    else:
        ev.append("没有关于/联系/产品这类基础页")
    if len(extra_pages) >= 2:
        pts += 20
        ev.append(f"另外 {len(extra_pages)} 个关键页可独立抓取")
    elif extra_pages:
        pts += 10
        ev.append("只有 1 个关键页可抓取")
    if len(page["h2"]) >= 3:
        pts += 15
        ev.append(f"{len(page['h2'])} 个二级标题，有层次")
    else:
        ev.append("二级标题不足，内容没有分层")
    dims["architecture_coverage"] = (clamp(pts), ev)

    # 4. 权威与信任
    pts, ev = 0, []
    if re.search(r"(关于我们|公司简介|About|成立于|创立于)", text, re.I) or "about" in joined:
        pts += 25
        ev.append("有主体/关于信息")
    else:
        ev.append("读不出这是谁在做这个站")
    if re.search(r"1[3-9]\d{9}|400[-\s]?\d{3}|[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.\w+", text):
        pts += 20
        ev.append("留了可核验的联系方式")
    else:
        ev.append("没有电话/邮箱")
    if re.search(r"(ICP|备案|统一社会信用代码|营业执照)", text):
        pts += 15
        ev.append("有备案/资质信息")
    ext = [l for l in page["links"] if l.startswith("http")]
    auth = [l for l in ext if host_matches(host_of(l), AUTHORITY_HOSTS)]
    if auth:
        pts += 20
        ev.append(f"引用了 {len(auth)} 个权威外部来源")
    else:
        ev.append("没有引用权威外部来源")
    soc = [l for l in ext if host_matches(host_of(l), SOCIAL_HOSTS)]
    if soc:
        pts += 20
        ev.append(f"链到 {len(soc)} 个社交主页，可交叉验证身份")
    else:
        ev.append("没有社交/第三方主页链接")
    dims["authority_trust"] = (clamp(pts), ev)

    # 5. 实体清晰度
    pts, ev = 0, []
    if brand and brand in page["title"]:
        pts += 25
        ev.append(f"品牌「{brand}」出现在标题")
    else:
        ev.append(f"标题里没有清晰品牌名（猜测为「{brand}」）")
    if brand and brand in page["desc"]:
        pts += 15
        ev.append("品牌出现在描述")
    if brand and any(brand in h for h in page["h1"]):
        pts += 25
        ev.append("品牌出现在一级标题")
    cnt = text.count(brand) if brand else 0
    if cnt >= 3:
        pts += 15
        ev.append(f"正文提到品牌 {cnt} 次，实体有密度")
    elif cnt:
        ev.append(f"正文只提品牌 {cnt} 次")
    else:
        ev.append('正文里没有出现品牌名，AI 认不出这是谁')
    org = [t for t in page["jsonld_types"] if t in (
        "Organization", "Corporation", "LocalBusiness", "Person", "Brand")]
    if org:
        pts += 20
        ev.append("JSON-LD 里声明了实体类型：" + "、".join(org))
    else:
        ev.append("JSON-LD 没有 Organization/LocalBusiness 实体声明")
    dims["entity_clarity"] = (clamp(pts), ev)

    # 6. 证据与引用
    pts, ev = 0, []
    units = re.findall(r"\d+(?:\.\d+)?\s*(?:mm|cm|kg|g|吨|万|亿|%|台|套|人|年|小时|mΩ|Ω|A|V)", text)
    if len(units) >= 5:
        pts += 30
        ev.append(f"{len(units)} 处带单位的具体参数")
    elif units:
        pts += 15
        ev.append(f"只有 {len(units)} 处带单位参数")
    else:
        ev.append("没有可引用的具体参数")
    years = re.findall(r"(?:19|20)\d{2}\s*年?", text)
    if years:
        pts += 15
        ev.append(f"出现 {len(set(years))} 个年份")
    else:
        ev.append("没有任何时间锚点")
    nonext_social = [l for l in ext if not host_matches(host_of(l), SOCIAL_HOSTS)]
    if nonext_social:
        pts += 20
        ev.append(f"{len(nonext_social)} 条外部引用链接")
    else:
        ev.append("没有外部引用（不引别人，别人也不会引你）")
    if page["tables"] or page["lists"] >= 3:
        pts += 15
        ev.append(f"有 {page['tables']} 个表格 / {page['lists']} 个列表，数据可被结构化抽取")
    else:
        ev.append("没有表格或结构化列表")
    if re.search(r"(据|根据|来源|数据来源|统计)", text):
        pts += 20
        ev.append("有「据/来源」类引用标记")
    else:
        ev.append("没有引用来源的表述")
    dims["evidence_citation"] = (clamp(pts), ev)

    # 7. 新鲜度
    pts, ev = 0, []
    lm = home_res["headers"].get("last-modified", "")
    if lm:
        pts += 25
        ev.append(f"Last-Modified：{lm}")
    else:
        ev.append("没有 Last-Modified 头")
    dates = []
    for n in page["jsonld_nodes"]:
        for k in ("dateModified", "datePublished"):
            if isinstance(n.get(k), str):
                dates.append(n[k][:10])
    if dates:
        pts += 25
        ev.append("JSON-LD 有日期：" + dates[0])
    else:
        ev.append("JSON-LD 没有 dateModified/datePublished")
    cy = re.findall(r"(?:©|copyright|Copyright)?\s*((?:19|20)\d{2})\s*(?:-\s*((?:19|20)\d{2}))?", text)
    latest = 0
    for m in cy:
        for g in m:
            if g and g.isdigit():
                latest = max(latest, int(g))
    this_year = time.localtime().tm_year
    if latest >= this_year:
        pts += 25
        ev.append(f"版权年份 {latest}，是今年")
    elif latest == this_year - 1:
        pts += 12
        ev.append(f"版权年份 {latest}，去年")
    elif latest:
        ev.append(f"版权年份停在 {latest}")
    else:
        ev.append("找不到版权年份")
    if re.search(r"(新闻|动态|博客|资讯|更新)", text):
        pts += 25
        ev.append("有新闻/动态类板块")
    else:
        ev.append("没有内容更新板块，站点像一次做完再不管")
    dims["freshness"] = (clamp(pts), ev)

    # 8. 结构化可提取
    pts, ev = 0, []
    if page["jsonld_types"]:
        pts += 35
        ev.append("JSON-LD 类型：" + "、".join(sorted(set(page["jsonld_types"]))[:6]))
    else:
        ev.append("完全没有 JSON-LD，机器读到的是纯文本")
    og = [k for k in page["metas"] if k.startswith("og:")]
    if len(og) >= 3:
        pts += 20
        ev.append(f"{len(og)} 个 Open Graph 标签")
    elif og:
        pts += 10
        ev.append(f"只有 {len(og)} 个 OG 标签")
    else:
        ev.append("没有 Open Graph 标签")
    if page["h1"] and page["h2"]:
        pts += 20
        ev.append("标题层级完整（H1 + H2）")
    elif page["h1"] or page["h2"]:
        pts += 10
        ev.append("标题层级不全")
    else:
        ev.append("没有任何标题层级")
    if page["tables"] or page["lists"]:
        pts += 25
        ev.append("有表格/列表，可被结构化解析")
    else:
        ev.append("没有表格/列表结构")
    dims["structured_extractability"] = (clamp(pts), ev)

    total = clamp(sum(dims[k][0] * WEIGHTS[k] for k in ORDER) / 100.0)
    return total, dims, brand


def run(target, max_extra=6):
    base = normalize(target)
    home = fetch(base)
    if home["status"] == 0 or not home["html"]:
        return {"input": target, "ok": False, "error": home["error"] or f"HTTP {home['status']}",
                "base": base}
    if not re.search(r"<html|<body|<!doctype", home["html"][:4000], re.I):
        return {"input": target, "ok": False, "error": "目标不是网页（可能返回了 JSON/纯文本）",
                "base": base}

    page = parse_html(home["html"])
    robots = get_robots(base)
    sitemap_ok, _ = get_extra(base, "/sitemap.xml")
    llms_ok, _ = get_extra(base, "/llms.txt")

    extras = []
    for p in ["/about", "/about-us", "/contact", "/product", "/products", "/service"]:
        if len(extras) >= max_extra:
            break
        ok, _ = get_extra(base, p)
        if ok:
            extras.append(p)

    total, dims, brand = score_site(base, home, page, robots, sitemap_ok, llms_ok, extras)
    return {
        "input": target,
        "ok": True,
        "base": base,
        "final_url": home["final_url"],
        "status": home["status"],
        "ms": home["ms"],
        "brand": brand,
        "title": page["title"],
        "desc": page["desc"],
        "total": total,
        "dims": {k: {"score": dims[k][0], "weight": WEIGHTS[k], "cn": DIM_CN[k],
                     "evidence": dims[k][1], "issue": pick_issue(dims[k][1])} for k in ORDER},
        "facts": {
            "text_len": len(re.sub(r"\s", "", page["text"])),
            "h1": len(page["h1"]), "h2": len(page["h2"]),
            "links": len(page["links"]), "imgs": page["imgs"],
            "jsonld": sorted(set(page["jsonld_types"])),
            "robots": robots["exists"],
            "robots_blocked": robots["blocked_bots"],
            "sitemap": sitemap_ok, "llms": llms_ok, "extra_pages": extras,
        },
        "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


# --------------------------------------------------------------- 输出

def print_result(r):
    if not r["ok"]:
        print(f"✗ {r['input']}  抓取失败：{r['error']}")
        return
    print("")
    print(f"  {r['brand']}  —  {r['final_url']}")
    print(f"  GEO {r['total']}/100   抓取 {r['ms']}ms   正文 {r['facts']['text_len']} 字")
    print("  " + "─" * 62)
    for k in ORDER:
        d = r["dims"][k]
        bar = "█" * int(round(d["score"] / 10)) + "·" * (10 - int(round(d["score"] / 10)))
        flag = "!" if d["score"] < 50 else (" " if d["score"] >= 75 else "·")
        print(f"  {flag} {d['cn']:<8} {bar} {d['score']:>5.1f}  权重{d['weight']}%")
    print("  " + "─" * 62)
    weak = [k for k in ORDER if r["dims"][k]["score"] < 60]
    if weak:
        print("  最该修的：")
        for k in weak[:3]:
            d = r["dims"][k]
            print(f"    · {d['cn']} {d['score']}：{d['issue']}")
    print("")


CSS = """
:root{--bg:#0C0F0C;--ink:#F2F3EE;--dim:#8C9188;--line:#22271F;--acc:#B4E23A;--warn:#E2B33A;--bad:#E2553A}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--ink);font:15px/1.65 -apple-system,"Segoe UI","Noto Sans SC",sans-serif;padding:48px 20px}
.wrap{max-width:880px;margin:0 auto}
.k{color:var(--acc);font-size:12px;letter-spacing:.18em;text-transform:uppercase;margin-bottom:10px}
h1{font-size:34px;line-height:1.2;font-weight:700;letter-spacing:-.02em;margin-bottom:10px}
.sub{color:var(--dim);font-size:14px}
.score{display:flex;align-items:flex-end;gap:14px;margin:34px 0 6px}
.big{font-size:64px;font-weight:800;line-height:1;color:var(--acc)}
.big small{font-size:18px;color:var(--dim);font-weight:400}
.panel{display:grid;grid-template-columns:370px 1fr;gap:30px;align-items:center;margin:28px 0;padding:26px;border:1px solid var(--line);border-radius:12px;background:#0F130F}
.dim{padding:12px 0;border-bottom:1px solid var(--line)}
.dim:last-child{border:0}
.dim-h{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:6px}
.dim-h b{font-size:15px}
.dim-h span{font-size:13px;color:var(--dim)}
.bar{height:6px;background:#1C211C;border-radius:3px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:3px}
.ev{color:var(--dim);font-size:12.5px;margin-top:5px;padding-left:10px;border-left:2px solid var(--line)}
.section{margin:36px 0}
.section h2{font-size:18px;margin-bottom:14px;padding-bottom:8px;border-bottom:1px solid var(--line)}
ul{list-style:none}
li{margin:10px 0;padding-left:16px;position:relative}
li:before{content:"";position:absolute;left:0;top:9px;width:5px;height:5px;background:var(--acc);border-radius:50%}
.foot{margin-top:44px;padding-top:18px;border-top:1px solid var(--line);color:var(--dim);font-size:12px}
.good{color:var(--acc)}.mid{color:var(--warn)}.low{color:var(--bad)}
@media(max-width:680px){.panel{grid-template-columns:1fr}h1{font-size:26px}.big{font-size:48px}}
"""


def color_for(s):
    return "#B4E23A" if s >= 75 else ("#E2B33A" if s >= 50 else "#E2553A")


def radar_svg(dims, size=360):
    cx = cy = size / 2
    radius = size / 2 - 74
    n = len(ORDER)
    angles = [-math.pi / 2 + i * 2 * math.pi / n for i in range(n)]

    def pt(i, ratio):
        a = angles[i]
        return (cx + math.cos(a) * radius * ratio, cy + math.sin(a) * radius * ratio)

    grids = ""
    for r_ in (0.25, 0.5, 0.75, 1.0):
        poly = " ".join(f"{pt(i, r_)[0]:.1f},{pt(i, r_)[1]:.1f}" for i in range(n))
        grids += f'<polygon points="{poly}" fill="none" stroke="#22271F"/>'

    shape = " ".join(
        f"{pt(i, r['score'] / 100)[0]:.1f},{pt(i, r['score'] / 100)[1]:.1f}"
        for i, r in enumerate(dims)
    )
    labels = ""
    for i, d in enumerate(dims):
        x, y = pt(i, 1.10)
        anchor = "middle"
        if x > cx + 10:
            anchor = "start"
        elif x < cx - 10:
            anchor = "end"
        labels += (f'<text x="{x:.1f}" y="{y:.1f}" fill="#8C9188" font-size="11" '
                   f'text-anchor="{anchor}">{d["cn"]}</text>')

    dots = "".join(
        f'<circle cx="{pt(i, r["score"] / 100)[0]:.1f}" cy="{pt(i, r["score"] / 100)[1]:.1f}" '
        f'r="3" fill="#B4E23A"/>' for i, r in enumerate(dims)
    )
    axes = "".join(
        f'<line x1="{cx}" y1="{cy}" x2="{pt(i, 1)[0]:.1f}" y2="{pt(i, 1)[1]:.1f}" stroke="#22271F"/>'
        for i in range(n)
    )
    return (f'<svg viewBox="0 0 {size} {size}" width="100%" style="max-width:{size}px">'
            f'{grids}{axes}<polygon points="{shape}" fill="rgba(180,226,58,.16)" '
            f'stroke="#B4E23A" stroke-width="2"/>{dots}{labels}</svg>')


def render_html(r):
    if not r["ok"]:
        return (f"<!doctype html><meta charset=utf-8><body style='background:#0C0F0C;color:#F2F3EE;"
                f"font-family:sans-serif;padding:40px'><h1>抓取失败</h1>"
                f"<p>{r['input']} — {r['error']}</p>")
    dims = [r["dims"][k] for k in ORDER]
    weak = sorted([k for k in ORDER if r["dims"][k]["score"] < 60],
                  key=lambda k: r["dims"][k]["score"])
    strong = sorted([k for k in ORDER if r["dims"][k]["score"] >= 75],
                    key=lambda k: -r["dims"][k]["score"])

    dim_rows = ""
    for d in dims:
        c = color_for(d["score"])
        ev = "".join(f"<div class='ev'>{e}</div>" for e in d["evidence"])
        dim_rows += (f"<div class='dim'><div class='dim-h'><b>{d['cn']}</b>"
                     f"<span>{d['score']} / 100 · 权重 {d['weight']}%</span></div>"
                     f"<div class='bar'><i style='width:{d['score']}%;background:{c}'></i></div>"
                     f"{ev}</div>")

    facts = r["facts"]
    stat = (f"正文 {facts['text_len']} 字 · H1×{facts['h1']} · H2×{facts['h2']} · "
            f"链接 {facts['links']} · 图片 {facts['imgs']} · "
            f"robots {'有' if facts['robots'] else '无'} · "
            f"sitemap {'有' if facts['sitemap'] else '无'} · "
            f"llms.txt {'有' if facts['llms'] else '无'}")

    fixes = ""
    for k in weak[:4]:
        d = r["dims"][k]
        fixes += f"<li><b>{d['cn']}（{d['score']}）</b> — {d['issue']}</li>"
    if not fixes:
        fixes = "<li>八个维度都过线，没有明显短板。</li>"

    keeps = ""
    for k in strong[:3]:
        d = r["dims"][k]
        keeps += f"<li><b>{d['cn']}（{d['score']}）</b> — {d['evidence'][0]}</li>"
    if not keeps:
        keeps = "<li>暂时没有一项能当卖点，先补基础。</li>"

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{r['brand']} · GEO 诊断 {r['total']}/100</title>
<style>{CSS}</style></head>
<body><div class="wrap">
<div class="k">GEOLite · GEO 站点体检</div>
<h1>{r['brand']}</h1>
<div class="sub">{r['final_url']}　扫描于 {r['scanned_at']}</div>
<div class="sub" style="margin-top:6px;color:#5E645C">{r['title']}</div>
<div class="score"><div class="big">{r['total']}<small>/100</small></div>
<div class="sub" style="padding-bottom:8px">{stat}</div></div>

<div class="panel">
<div>{radar_svg(dims)}</div>
<div>{dim_rows}</div>
</div>

<div class="section"><h2>应该先改的</h2><ul>{fixes}</ul></div>
<div class="section"><h2>还站得住的</h2><ul>{keeps}</ul></div>

<div class="section"><h2>怎么用这份分</h2>
<ul>
<li>分数只在同一把尺子下有比较意义：换工具、换权重，绝对值会变，看趋势别看单点。</li>
<li>扫描只读公开页面，不改你的站、不碰后台。改完再扫一次，比分数涨没涨。</li>
<li>没有一项能靠单点冲上去：GEO 是「机器能不能读懂你」的总和，不是关键词密度。</li>
</ul></div>

<div class="foot">GEOLite v{VERSION} · 零依赖 · 开源 · 只做测量，不承诺结果<br>
本报告由公开页面自动生成，未登录、未修改站点。</div>
</div></body></html>"""


# --------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="geolite",
        description="GEOLite — 一个文件量出网站的 GEO 底子。零依赖。")
    ap.add_argument("target", nargs="?", help="域名或 URL，例如 example.com")
    ap.add_argument("--batch", help="批量：每行一个域名")
    ap.add_argument("-o", "--out", help="HTML 报告输出路径（批量时视为目录）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--no-report", action="store_true", help="不生成 HTML")
    ap.add_argument("-v", "--version", action="version", version=f"GEOLite {VERSION}")
    args = ap.parse_args(argv)

    targets = []
    if args.batch:
        with open(args.batch, "r", encoding="utf-8") as f:
            targets = [x.strip() for x in f if x.strip() and not x.startswith("#")]
    elif args.target:
        targets = [args.target]
    if not targets:
        ap.print_help()
        return 1

    results = []
    for t in targets:
        print(f"→ 扫描 {t} ...")
        results.append(run(t))

    if args.json:
        print(json.dumps(results if len(results) > 1 else results[0],
                         ensure_ascii=False, indent=2))
        return 0

    for r in results:
        print_result(r)

    if not args.no_report:
        for r in results:
            if not r["ok"]:
                continue
            if args.out:
                if len(results) > 1:
                    import os
                    os.makedirs(args.out, exist_ok=True)
                    path = os.path.join(args.out, f"{r['brand']}-geolite.html")
                else:
                    path = args.out
            else:
                slug = re.sub(r"[^a-zA-Z0-9.\-]+", "_", host_of(r["final_url"])) or "report"
                path = f"{slug}-geolite.html"
            with open(path, "w", encoding="utf-8") as f:
                f.write(render_html(r))
            print(f"  报告 → {path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
