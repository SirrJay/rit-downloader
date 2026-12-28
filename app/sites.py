"""Extra sites for the download engine (yt-dlp): Threads.

Threads only sends its posts to a real browser, so the page is opened invisibly in the app's own browser profile
(browserctl) and the video addresses are read from it. Everything else (audio, parts, folders, library) then works
exactly as for other sites.
"""
import re

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import ExtractorError

import browserctl

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


class RitThreadsIE(InfoExtractor):
    IE_NAME = "threads"
    IE_DESC = "Threads (posts with videos)"
    _VALID_URL = r"https?://(?:www\.)?threads\.(?:net|com)/(?:@(?P<user>[\w.]+)/post|t)/(?P<id>[\w-]+)"

    def _real_extract(self, url):
        code, user = self._match_valid_url(url).group("id", "user")
        url = re.sub(r"threads\.net", "threads.com", url)
        try:
            page = browserctl.render_videos(url, wait=14)
        except Exception as ex:
            raise ExtractorError(f"Threads could not be opened: {ex}", expected=True)
        vids = page.get("videos") or []
        if not vids:
            raise ExtractorError("No video was found in this Threads post", expected=True)
        user = user or (re.search(r"@([\w.]+)", page.get("url") or "") or [None, None])[1] or "threads"
        text = re.sub(r"\s+", " ", page.get("desc") or "").strip()
        title = (text[:90] + "...") if len(text) > 90 else (text or f"Threads video by @{user}")

        def entry(i, v):
            return {
                "id": code if len(items) == 1 else f"{code}_{i + 1}",
                "title": title if len(items) == 1 else f"{title} ({i + 1})",
                "description": text, "uploader": user, "uploader_id": user, "channel": user, "channel_id": f"threads:{user}",
                "uploader_url": f"https://www.threads.com/@{user}", "webpage_url": url,
                "thumbnail": v.get("poster") or page.get("image"), "duration": v.get("d") or None,
                "formats": [{"url": v["src"], "ext": "mp4", "width": v.get("w") or None, "height": v.get("h") or None,
                             "vcodec": "h264", "acodec": "aac", "format_id": "mp4",          # Threads serves H.264 + AAC MP4
                             "http_headers": {"Referer": "https://www.threads.com/", "User-Agent": UA}}],
            }
        mine = [v for v in vids if f"/post/{code}" in (v.get("post") or "")]
        vids = mine or vids[:1]                 # never the videos of replies or of other posts on the page
        seen, items = set(), []
        for v in vids:                          # the post's own video(s) first; replies can repeat them
            if v["src"] not in seen:
                seen.add(v["src"])
                items.append(v)
        if len(items) == 1:
            return entry(0, items[0])
        return self.playlist_result([entry(i, v) for i, v in enumerate(items)], code, title)


def install():
    """Put the extra extractors in front of yt-dlp's own list (first match wins)."""
    from yt_dlp.extractor import import_extractors
    from yt_dlp.globals import extractors
    import_extractors()
    cur = extractors.value
    if "RitThreadsIE" not in cur:
        extractors.value = {"RitThreadsIE": RitThreadsIE, **cur}
