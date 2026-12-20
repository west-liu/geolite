#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GEOLite web wrapper — stdlib http.server, no third-party deps.

单表单：官网网址选填，资料内容选填，至少填一个。
  GET/POST /scan          统一诊断入口
  POST /extract           文件转文字（txt/md/csv/html/docx/pdf）
"""
import html as _html
import io
import json
import re
import urllib.parse
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer

import geolite

PORT = 8899
MAX_UPLOAD = 12 * 1024 * 1024

HOME_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI 能在网上找到你吗 · GEO 诊断</title>
<style>
:root{--bg:#0C0F0C;--ink:#F2F3EE;--dim:#8C9188;--line:#22271F;--acc:#B4E23A}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--ink);font:15px/1.65 -apple-system,"Noto Sans SC",sans-serif;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px}
.wrap{max-width:600px;width:100%}
.k{color:var(--acc);font-size:12px;letter-spacing:.18em;text-transform:uppercase;margin-bottom:12px}
h1{font-size:30px;line-height:1.25;margin-bottom:14px}
.sub{color:var(--dim);font-size:14px;margin-bottom:24px}
label{display:block;font-size:13px;color:var(--dim);margin:14px 0 6px}
label .opt{color:#5E645C;font-weight:400}
input,textarea{width:100%;background:#141814;border:1px solid var(--line);border-radius:10px;color:var(--ink);padding:13px 15px;font:inherit;outline:none}
input:focus,textarea:focus{border-color:var(--acc)}
textarea{min-height:140px;resize:vertical;line-height:1.6}
button{margin-top:18px;width:100%;background:var(--acc);color:#0C0F0C;border:0;border-radius:10px;padding:14px 22px;font:inherit;font-weight:700;cursor:pointer}
.uprow{display:flex;align-items:center;gap:10px;margin-top:-2px}
.upbtn{margin:0;width:auto;background:transparent;color:var(--acc);border:1px solid var(--acc);border-radius:8px;padding:7px 13px;font-size:13px;font-weight:600;cursor:pointer}
.upmsg{color:var(--dim);font-size:12.5px}
.upmsg.err{color:#E8836A}
.tip{margin-top:18px;color:var(--dim);font-size:12.5px}
</style></head>
<body><div class="wrap">
<div class="k">GEO 诊断</div>
<h1>客户在 AI 里搜你的行业，能找到你吗？</h1>
<div class="sub">有官网就填网址；没官网，把公司简介、产品资料、报价文案贴进来。两样都可以只填一样，不动你的网站、不碰后台。</div>

<form method="post" action="/scan">
<label>官网网址 <span class="opt">（选填，有官网就填这个）</span></label>
<input name="url" placeholder="example.com 或 https://www.example.com" autocomplete="off">

<label>公司名称 <span class="opt">（选填，没官网时建议填上）</span></label>
<input name="company" placeholder="例如：东莞市海业五金电子有限公司" autocomplete="off">

<label>资料内容 <span class="opt">（选填：简介、产品、规格、产能、案例、联系方式等文字）</span></label>
<div class="uprow">
<button type="button" class="upbtn" id="pick">上传文件，自动填进来</button>
<span class="upmsg" id="msg">支持 txt / md / csv / docx / pdf</span>
</div>
<input type="file" id="file" accept=".txt,.md,.csv,.html,.htm,.docx,.pdf" style="display:none">
<textarea name="text" id="text" placeholder="把宣传册、招聘文案、产品表里的文字粘贴到这里；也可以点上面的按钮直接传文件。"></textarea>

<label>已有公开页面链接 <span class="opt">（选填，招聘 / B2B / 地图等，多个用逗号或换行隔开）</span></label>
<input name="links" placeholder="https://...（可选）">

<button type="submit">开始检查</button>
</form>

<div class="tip">分数看趋势：改完再查一次对比变化；不承诺固定周期内被 AI 点名。图片（jpg/png）暂不能直接读字，请先转成文字或发我处理。</div>
</div>
<script>
var pick=document.getElementById('pick'),file=document.getElementById('file'),text=document.getElementById('text'),msg=document.getElementById('msg');
pick.onclick=function(){file.click()};
file.onchange=function(){
  var f=file.files[0]; if(!f) return;
  msg.className='upmsg'; msg.textContent='正在读取 '+f.name+' ...';
  var fd=new FormData(); fd.append('file',f);
  fetch('extract',{method:'POST',body:fd}).then(function(r){return r.json()}).then(function(d){
    if(d.ok){
      text.value=(text.value?text.value+'\\n\\n':'')+d.text;
      msg.className='upmsg'; msg.textContent='已读入 '+f.name+'（'+d.chars+' 字）';
    }else{
      msg.className='upmsg err'; msg.textContent=d.message;
    }
  }).catch(function(){ msg.className='upmsg err'; msg.textContent='上传失败，换 txt 再试'; });
};
</script>
</body></html>"""


def _error_page(msg):
    return ("<!doctype html><meta charset=utf-8><body style='background:#0C0F0C;color:#F2F3EE;"
            "font-family:sans-serif;padding:40px'><h1>无法检查</h1><p>%s</p>"
            "<p><a href='/geo-check/' style='color:#B4E23A'>返回首页</a></p></body>" % msg)


def _tidy(s):
    s = s.replace('\r\n', '\n').replace('\r', '\n')
    s = re.sub(r'[ \t]+', ' ', s)
    s = re.sub(r'\n{3,}', '\n\n', s)
    return s.strip()


def _decode_text(data):
    for enc in ('utf-8', 'utf-8-sig', 'gb18030', 'big5'):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode('utf-8', 'ignore')


def _docx_text(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    xml = z.read('word/document.xml').decode('utf-8', 'ignore')
    xml = xml.replace('</w:p>', '\n').replace('<w:br/>', '\n').replace('<w:br />', '\n')
    xml = re.sub(r'<w:tab[^>]*/>', '\t', xml)
    plain = re.sub(r'<[^>]+>', '', xml)
    return _html.unescape(plain)


def _pdf_text(data):
    chunks = []
    for m in re.finditer(rb'stream\r?\n(.*?)endstream', data, re.S):
        raw = m.group(1)
        try:
            dec = zlib.decompress(raw)
        except Exception:
            try:
                dec = zlib.decompressobj().decompress(raw)
            except Exception:
                continue
        line = []
        for tm in re.finditer(rb'\((?:\\.|[^()\\])*\)', dec):
            s = tm.group(0)[1:-1]
            s = s.replace(b'\\(', b'(').replace(b'\\)', b')').replace(b'\\\\', b'\\')
            try:
                line.append(s.decode('utf-8'))
            except UnicodeDecodeError:
                line.append(s.decode('latin-1', 'ignore'))
        if line:
            chunks.append(''.join(line))
    return '\n'.join(chunks)


def _extract(name, data):
    low = (name or '').lower()
    if low.endswith(('.txt', '.md', '.csv', '.tsv')):
        return _tidy(_decode_text(data))
    if low.endswith(('.html', '.htm')):
        raw = _decode_text(data)
        raw = re.sub(r'(?is)<(script|style).*?</\1>', ' ', raw)
        raw = re.sub(r'<[^>]+>', '\n', raw)
        return _tidy(_html.unescape(raw))
    if low.endswith('.docx'):
        return _tidy(_docx_text(data))
    if low.endswith('.doc'):
        raise ValueError('老版 .doc 读不了，请另存为 .docx 或 txt')
    if low.endswith('.pdf'):
        txt = _tidy(_pdf_text(data))
        if len(re.sub(r'\s', '', txt)) < 30:
            raise ValueError('这个 PDF 是图片或加密字体，抽不出文字，请另存为 txt 或发我处理')
        return txt
    if low.endswith(('.png', '.jpg', '.jpeg', '.webp', '.bmp')):
        raise ValueError('图片暂不能直接读字，请转成文字或发我 OCR')
    raise ValueError('不支持这种文件，请用 txt / md / csv / docx / pdf')


def _parse_multipart(ctype, body):
    m = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', ctype or '')
    if not m:
        raise ValueError('bad multipart')
    boundary = (m.group(1) or m.group(2)).strip().encode()
    fields = {}
    for part in body.split(b'--' + boundary):
        part = part.lstrip(b'\r\n')
        if not part or part.startswith(b'--'):
            continue
        if b'\r\n\r\n' not in part:
            continue
        head, data = part.split(b'\r\n\r\n', 1)
        if data.endswith(b'\r\n'):
            data = data[:-2]
        htext = head.decode('utf-8', 'ignore')
        nm = re.search(r'name="([^"]*)"', htext)
        fn = re.search(r'filename="([^"]*)"', htext)
        key = nm.group(1) if nm else ''
        fields[key] = (fn.group(1) if fn else '', data)
    return fields


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj):
        self._send(200, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _serve(self, q):
        url = (q.get("url") or [""])[0].strip()
        company = (q.get("company") or [""])[0].strip()
        text = (q.get("text") or [""])[0].strip()
        links_raw = (q.get("links") or [""])[0].strip()
        links = [x.strip() for x in links_raw.replace(",", "\n").splitlines() if x.strip()]

        if url:
            r = geolite.run(url)
            if not r["ok"]:
                self._send(200, _error_page(f"{url} — {geolite.plainify(r['error'])}"))
                return
        elif text:
            r = geolite.run_text(company, text, links)
            if not r["ok"]:
                self._send(200, _error_page(geolite.plainify(r["error"])))
                return
        else:
            self._send(200, _error_page("至少填一个：官网网址，或把资料内容贴进来。"))
            return
        self._send(200, geolite.render_html(r))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(parsed.query)
        if parsed.path in ("/", "/geo-check/", "/geo-check"):
            self._send(200, HOME_HTML)
            return
        if parsed.path in ("/scan", "/geo-check/scan", "/scan-text", "/geo-check/scan-text"):
            self._serve(q)
            return
        self._send(404, "not found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD:
            self._json({"ok": False, "message": "文件太大（上限 12MB）"})
            return
        body = self.rfile.read(length) if length else b""

        if parsed.path in ("/extract", "/geo-check/extract"):
            ctype = self.headers.get("Content-Type") or ""
            try:
                fields = _parse_multipart(ctype, body)
                name, data = fields.get("file", ("", b""))
                if not data:
                    self._json({"ok": False, "message": "没收到文件"})
                    return
                txt = _extract(name, data)
                if not txt:
                    self._json({"ok": False, "message": "文件里没读到文字"})
                    return
                self._json({"ok": True, "text": txt[:200000], "chars": len(txt)})
            except Exception as e:
                self._json({"ok": False, "message": str(e)})
            return

        if parsed.path not in ("/scan", "/geo-check/scan", "/scan-text", "/geo-check/scan-text"):
            self._send(404, "not found")
            return
        q = urllib.parse.parse_qs(body.decode("utf-8", "ignore"))
        self._serve(q)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
