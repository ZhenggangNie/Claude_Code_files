#!/usr/bin/env python3
"""YouTube MCP server — exposes transcript and metadata tools to Claude."""

import re
import json
from typing import Any
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp import types
from youtube_transcript_api import YouTubeTranscriptApi, TranscriptsDisabled, NoTranscriptFound
import yt_dlp


app = Server("youtube-mcp")


def extract_video_id(url_or_id: str) -> str:
    """Extract the 11-char video ID from a URL or return it directly."""
    url_or_id = url_or_id.strip()
    # Already a bare ID
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url_or_id):
        return url_or_id
    # youtu.be/ID
    m = re.search(r"youtu\.be/([A-Za-z0-9_-]{11})", url_or_id)
    if m:
        return m.group(1)
    # ?v=ID or &v=ID
    m = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", url_or_id)
    if m:
        return m.group(1)
    # /embed/ID or /shorts/ID
    m = re.search(r"/(?:embed|shorts|v)/([A-Za-z0-9_-]{11})", url_or_id)
    if m:
        return m.group(1)
    raise ValueError(f"Could not parse a YouTube video ID from: {url_or_id!r}")


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="get_transcript",
            description=(
                "Fetch the full transcript / captions for a YouTube video. "
                "Accepts a video URL (any format) or bare video ID. "
                "Returns timestamped text segments joined into a readable transcript. "
                "Use this to read, summarise, or quote from any YouTube video."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "video": {
                        "type": "string",
                        "description": "YouTube URL or video ID (e.g. https://youtu.be/dQw4w9WgXcQ or dQw4w9WgXcQ)",
                    },
                    "language": {
                        "type": "string",
                        "description": "Preferred language code, e.g. 'en', 'fr'. Falls back to any available transcript.",
                        "default": "en",
                    },
                },
                "required": ["video"],
            },
        ),
        types.Tool(
            name="get_video_info",
            description=(
                "Fetch metadata for a YouTube video: title, channel, description, "
                "duration, view count, upload date, and available caption languages. "
                "Accepts a video URL or bare video ID."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "video": {
                        "type": "string",
                        "description": "YouTube URL or video ID",
                    },
                },
                "required": ["video"],
            },
        ),
        types.Tool(
            name="list_transcript_languages",
            description=(
                "List all available transcript/caption languages for a YouTube video, "
                "including whether each is manually created or auto-generated."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "video": {
                        "type": "string",
                        "description": "YouTube URL or video ID",
                    },
                },
                "required": ["video"],
            },
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
    if name == "get_transcript":
        return await _get_transcript(arguments)
    if name == "get_video_info":
        return await _get_video_info(arguments)
    if name == "list_transcript_languages":
        return await _list_languages(arguments)
    raise ValueError(f"Unknown tool: {name}")


async def _get_transcript(args: dict) -> list[types.TextContent]:
    video_id = extract_video_id(args["video"])
    lang = args.get("language", "en")

    try:
        api = YouTubeTranscriptApi()
        transcript_list = api.list(video_id)

        # Try requested language first, then fall back to any available
        try:
            transcript = transcript_list.find_transcript([lang])
        except NoTranscriptFound:
            transcript = transcript_list.find_transcript(
                [t.language_code for t in transcript_list]
            )

        fetched = transcript.fetch()
        # Format: [HH:MM:SS] text
        lines = []
        for seg in fetched:
            start = seg.start
            h = int(start // 3600)
            m = int((start % 3600) // 60)
            s = int(start % 60)
            ts = f"[{h:02d}:{m:02d}:{s:02d}]" if h else f"[{m:02d}:{s:02d}]"
            lines.append(f"{ts} {seg.text}")

        header = (
            f"Transcript for video {video_id} "
            f"(language: {transcript.language}, "
            f"{'auto-generated' if transcript.is_generated else 'manual'})\n\n"
        )
        return [types.TextContent(type="text", text=header + "\n".join(lines))]

    except TranscriptsDisabled:
        return [types.TextContent(type="text", text=f"Transcripts are disabled for video {video_id}.")]
    except NoTranscriptFound:
        return [types.TextContent(type="text", text=f"No transcript found for video {video_id}.")]
    except Exception as e:
        return [types.TextContent(type="text", text=f"Error fetching transcript: {e}")]


async def _get_video_info(args: dict) -> list[types.TextContent]:
    video_id = extract_video_id(args["video"])
    url = f"https://www.youtube.com/watch?v={video_id}"

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": False,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        duration_s = info.get("duration", 0) or 0
        h, rem = divmod(int(duration_s), 3600)
        m, s = divmod(rem, 60)
        duration_str = f"{h}h {m}m {s}s" if h else f"{m}m {s}s"

        # Available subtitle languages
        subs = list((info.get("subtitles") or {}).keys())
        auto_subs = list((info.get("automatic_captions") or {}).keys())

        result = {
            "video_id": video_id,
            "url": url,
            "title": info.get("title", "N/A"),
            "channel": info.get("uploader", "N/A"),
            "channel_url": info.get("uploader_url", "N/A"),
            "upload_date": info.get("upload_date", "N/A"),
            "duration": duration_str,
            "view_count": info.get("view_count", "N/A"),
            "like_count": info.get("like_count", "N/A"),
            "description": (info.get("description") or "")[:800],
            "manual_caption_languages": subs,
            "auto_caption_languages": auto_subs[:20],
        }

        text = json.dumps(result, indent=2, ensure_ascii=False)
        return [types.TextContent(type="text", text=text)]

    except Exception as e:
        return [types.TextContent(type="text", text=f"Error fetching video info: {e}")]


async def _list_languages(args: dict) -> list[types.TextContent]:
    video_id = extract_video_id(args["video"])

    try:
        api = YouTubeTranscriptApi()
        transcript_list = api.list(video_id)
        lines = [f"Available transcripts for {video_id}:\n"]
        for t in transcript_list:
            kind = "auto-generated" if t.is_generated else "manual"
            lines.append(f"  {t.language_code:8s} {t.language} ({kind})")

        return [types.TextContent(type="text", text="\n".join(lines))]

    except TranscriptsDisabled:
        return [types.TextContent(type="text", text=f"Transcripts are disabled for video {video_id}.")]
    except Exception as e:
        return [types.TextContent(type="text", text=f"Error listing languages: {e}")]


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
