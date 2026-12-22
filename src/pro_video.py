"""Single-video downloads. Only supported platform links reach yt-dlp."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Event
from urllib.parse import parse_qs, urljoin, urlsplit

import psutil
import requests
from PySide6.QtCore import QThread, Signal

from project_paths import PROJECT_ROOT

MEDIA = (Path(sys.executable).parent / "tools/media" if getattr(sys, "frozen", False)
         else PROJECT_ROOT / ".cache/media")
PLATFORMS = {"douyin.com", "bilibili.com", "b23.tv", "iesdouyin.com"}


def canonical_video(text, get=requests.get):
    match = re.search(r'https?://[a-zA-Z0-9./_?=%&+#~-]+', text)
    if not match:
        raise ValueError("请粘贴抖音或 B 站的视频链接或分享文字。")
    url = match[0]
    for _ in range(5):
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme not in ("https", "http") or parsed.netloc != host
                or not any(host == d or host.endswith("." + d) for d in PLATFORMS)):
            break
        if host in ("bilibili.com", "www.bilibili.com", "m.bilibili.com"):
            video = re.fullmatch(r"/video/(BV[A-Za-z0-9]{10}|av\d+)/?", parsed.path)
            if video:
                page = parse_qs(parsed.query).get("p", [""])[0]
                return "https://www.bilibili.com/video/" + video[1] + (
                    "?p=" + page if re.fullmatch(r"[1-9]\d{0,4}", page) else "")
        if host in ("douyin.com", "www.douyin.com", "www.iesdouyin.com", "m.douyin.com"):
            video = re.fullmatch(r"/(?:share/)?video/(\d{6,24})/?", parsed.path)
            vid = video[1] if video else parse_qs(parsed.query).get("modal_id", [""])[0]
            if re.fullmatch(r"\d{6,24}", vid):
                return "https://www.douyin.com/video/" + vid
        if host not in ("b23.tv", "v.douyin.com", "www.bilibili.com", "www.iesdouyin.com"):
            break
        with get(parsed._replace(scheme="https").geturl(), timeout=(5, 8), stream=True,
                 allow_redirects=False, headers={"User-Agent": "Mozilla/5.0"}) as response:
            if not response.is_redirect:
                break
            url = urljoin(url, response.headers["Location"])
    raise ValueError("链接未指向单条视频。请在浏览器打开视频后复制完整地址。")


def cookie_copy(source, destination, domain):
    if source.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Cookie 文件过大，请只导出当前平台的 cookies.txt。")
    rows = []
    for line in source.read_text(encoding="utf-8-sig").splitlines():
        parts = line.removeprefix("#HttpOnly_").split("\t")
        host = parts[0].lstrip(".").lower()
        if len(parts) == 7 and (host == domain or host.endswith("." + domain)):
            rows.append(line)
    if not rows:
        raise ValueError("未找到该平台的 Cookie，请选择 Netscape 格式的 cookies.txt。")
    destination.write_text("# Netscape HTTP Cookie File\n" + "\n".join(rows) + "\n", encoding="utf-8")


def command(url, folder, cookies=None):
    args = [str(MEDIA / "yt-dlp.exe"), "--ignore-config", "--no-plugin-dirs", "--no-playlist",
            "--no-overwrites", "--windows-filenames", "--newline", "--encoding", "utf-8",
            "--socket-timeout", "15", "--retries", "2", "--ffmpeg-location", str(MEDIA),
            "--progress-template", "download:OMINI:%(progress._percent_str)s",
            "--print", "after_move:FILE:%(filepath)s", "--no-simulate", "--progress",
            "-P", str(folder), "-o", "%(title).80s [%(id)s].%(ext)s"]
    if cookies:
        args.extend(["--cookies", str(cookies)])
    return [*args, "--", url]


def public_douyin(video_id, folder, cancel, progress):
    """Save the public share page's original watermarked MP4 when available."""
    share = f"https://www.iesdouyin.com/share/video/{video_id}/"
    headers = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                             "AppleWebKit/605.1.15 Version/17.0 Mobile/15E148 Safari/604.1"}
    with requests.get(share, headers=headers, timeout=(5, 12), allow_redirects=False) as page:
        page.raise_for_status()
        raw = page.content.decode().partition("window._ROUTER_DATA")[2].partition("=")[2]
        data, _ = json.JSONDecoder().raw_decode(raw.lstrip())
    items = (item for entry in data["loaderData"].values() if entry
             for item in entry.get("videoInfoRes", {}).get("item_list", []))
    item = next((i for i in items if i.get("aweme_id") == video_id), None)
    if not item or item.get("prevent_download") or cancel.is_set():
        return None
    target = folder / f"Douyin-{video_id}.mp4"
    if target.is_file() and target.stat().st_size:
        return target
    url = item["video"]["play_addr"]["url_list"][0]
    headers["Referer"] = share
    for _ in range(4):
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc != parsed.hostname or
                not (parsed.hostname == "aweme.snssdk.com" or parsed.hostname.endswith(".douyinvod.com"))):
            return None
        with requests.get(url, headers=headers, timeout=(5, 15), allow_redirects=False, stream=True) as media:
            if media.is_redirect:
                url = urljoin(url, media.headers["Location"])
                continue
            if media.status_code != 200 or not media.headers.get("Content-Type", "").startswith("video/mp4"):
                return None
            size = int(media.headers.get("Content-Length", 0))
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                part = Path(tmp) / "video.part"
                with part.open("wb") as stream:
                    for chunk in media.iter_content(128 * 1024):
                        if cancel.is_set() or (not stream.tell() and chunk[4:8] != b"ftyp"):
                            return None
                        stream.write(chunk)
                        if size:
                            progress(min(99, stream.tell() * 100 // size))
                    if not stream.tell() or (size and stream.tell() != size):
                        return None
                part.rename(target)
                return target
    return None


class VideoJob(QThread):
    status = Signal(str)
    progress = Signal(int)

    def __init__(self, text, folder, cookies):
        super().__init__()
        self.text, self.folder, self.cookies = text, folder, cookies
        self.cancel = Event()
        self.process = None
        self.result = "下载已取消。"

    def stop(self):
        self.cancel.set()
        proc = self.process
        if proc and proc.poll() is None:
            try:
                parent = psutil.Process(proc.pid)
                for child in reversed(parent.children(recursive=True)):
                    try:
                        child.kill()
                    except psutil.NoSuchProcess:
                        pass
                parent.kill()
            except psutil.Error:
                proc.kill()

    def run(self):
        try:
            self.download()
        except requests.RequestException:
            self.result = "分享链接解析失败，请检查网络或粘贴完整的视频地址。"
        except (OSError, UnicodeError):
            self.result = "请检查保存目录、Cookie 文件和视频组件是否可用。"
        except ValueError as exc:
            self.result = str(exc)
        if self.cancel.is_set():
            self.result = "下载已取消。"

    def download(self):
        url = canonical_video(self.text)
        self.folder.mkdir(parents=True, exist_ok=True)
        if "douyin.com/" in url:
            self.status.emit("正在读取抖音公开分享页…")
            try:
                saved = public_douyin(url.rsplit("/", 1)[1], self.folder, self.cancel, self.progress.emit)
            except (requests.RequestException, ValueError, KeyError, TypeError, IndexError, AttributeError):
                saved = None
            if saved:
                self.progress.emit(100)
                self.result = "已保存 · " + saved.name
                return
        if self.cancel.is_set():
            return
        with tempfile.TemporaryDirectory(prefix="omini-video-") as tmp:
            cookies = None
            if self.cookies:
                cookies = Path(tmp) / "cookies.txt"
                domain = "douyin.com" if "douyin.com/" in url else "bilibili.com"
                cookie_copy(Path(self.cookies), cookies, domain)
            if self.cancel.is_set():
                return
            output = None
            self.status.emit("正在获取视频信息…")
            self.result = "下载失败，请检查网络、视频权限及剩余磁盘空间。"
            with subprocess.Popen(command(url, self.folder, cookies), stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                                  encoding="utf-8", errors="replace",
                                  creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                self.process = proc
                if self.cancel.is_set():
                    self.stop()
                for line in proc.stdout:
                    percent = re.search(r"OMINI:\s*([\d.]+)%", line)
                    if percent:
                        self.status.emit("正在下载音视频，完成后自动合并…")
                        self.progress.emit(min(99, int(float(percent[1]))))
                    elif line.startswith("FILE:"):
                        output = Path(line[5:].strip())
                    elif any(word in line.lower() for word in ("cookie", "403", "login", "412")):
                        self.result = "平台要求验证。请在浏览器确认能播放，选择最新的本站 cookies.txt 后重试。"
                if not proc.wait() and output and output.is_file() and output.stat().st_size:
                    self.progress.emit(100)
                    self.result = "已保存 · " + output.name
