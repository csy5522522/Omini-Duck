# Omini Duck Pro 视频组件

以下工具作为独立程序运行。

- [yt-dlp 2026.12.12 Windows x64](https://github.com/yt-dlp/yt-dlp/releases/tag/2026.12.12) · [对应源码及第三方许可](https://github.com/yt-dlp/yt-dlp/tree/2026.12.12#license)。预编译程序包含 GPLv3+ 组件。
- [FFmpeg 7.1](https://ffmpeg.org/releases/ffmpeg-7.1.tar.xz) · [imageio-ffmpeg 0.6.0 Windows x64](https://pypi.org/project/imageio-ffmpeg/0.6.0/) · 在工具目录运行 `ffmpeg.exe -L` 查看许可，运行 `ffmpeg.exe -buildconf` 查看构建参数。
- [GNU GPL v3](https://www.gnu.org/licenses/gpl-3.0.html) · [GNU GPL v2](https://www.gnu.org/licenses/old-licenses/gpl-2.0.html)

构建脚本 `scripts/pro_media.py` 固定二进制版本及 SHA-256。仅下载你有权保存的视频。
