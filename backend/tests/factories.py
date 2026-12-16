"""Small factories for yt-dlp-shaped payloads used in tests."""


def video_info(**overrides):
    """A single-video payload with progressive and adaptive formats."""
    info = {
        "_type": "video",
        "id": "dQw4w9WgXcQ",
        "title": "Example Video",
        "channel": "Example Channel",
        "channel_id": "UCexample",
        "uploader": "Example Channel",
        "duration": 213,
        "view_count": 1500000,
        "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg",
        "upload_date": "20091025",
        "live_status": "not_live",
        "is_live": False,
        "availability": "public",
        "age_limit": 0,
        "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "formats": [
            {
                "format_id": "sb0",
                "ext": "mhtml",
                "vcodec": "none",
                "acodec": "none",
            },
            {
                "format_id": "137",
                "ext": "mp4",
                "vcodec": "avc1.640028",
                "acodec": "none",
                "width": 1920,
                "height": 1080,
                "fps": 30,
                "tbr": 4000.0,
                "filesize": 80000000,
                "protocol": "https",
                "dynamic_range": "SDR",
            },
            {
                "format_id": "248",
                "ext": "webm",
                "vcodec": "vp9",
                "acodec": "none",
                "width": 1920,
                "height": 1080,
                "fps": 30,
                "tbr": 3000.0,
                "filesize_approx": 60000000,
                "protocol": "https",
                "dynamic_range": "SDR",
            },
            {
                "format_id": "22",
                "ext": "mp4",
                "vcodec": "avc1.64001F",
                "acodec": "mp4a.40.2",
                "width": 1280,
                "height": 720,
                "fps": 30,
                "tbr": 1500.0,
                "filesize_approx": 30000000,
                "protocol": "https",
            },
            {
                "format_id": "140",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.40.2",
                "abr": 128.0,
                "audio_channels": 2,
                "filesize": 3400000,
                "protocol": "https",
                "language": "en",
            },
            {
                "format_id": "251",
                "ext": "webm",
                "vcodec": "none",
                "acodec": "opus",
                "abr": 160.0,
                "audio_channels": 2,
                "filesize": 4200000,
                "protocol": "https",
            },
        ],
    }
    info.update(overrides)
    return info


def playlist_info(**overrides):
    """A flat playlist payload with three entries."""
    info = {
        "_type": "playlist",
        "id": "PLexample1234567890",
        "title": "Example Playlist",
        "channel": "Example Channel",
        "uploader": "Example Channel",
        "playlist_count": 42,
        "webpage_url": "https://www.youtube.com/playlist?list=PLexample1234567890",
        "thumbnails": [
            {"url": "https://i.ytimg.com/vi/aaa/default.jpg", "width": 120, "height": 90},
            {"url": "https://i.ytimg.com/vi/aaa/hqdefault.jpg", "width": 480, "height": 360},
        ],
        "entries": [
            {
                "id": "aaaaaaaaaaa",
                "title": "First Entry",
                "duration": 100,
                "uploader": "Channel A",
                "uploader_url": "https://www.youtube.com/@a",
                "url": "https://www.youtube.com/watch?v=aaaaaaaaaaa",
                "view_count": 1000,
                "thumbnails": [{"url": "https://i.ytimg.com/vi/aaa/mq.jpg", "width": 320, "height": 180}],
            },
            {
                "id": "bbbbbbbbbbb",
                "title": "Second Entry",
                "duration": 200,
                "uploader": "Channel B",
                "url": "https://www.youtube.com/watch?v=bbbbbbbbbbb",
                "view_count": 2000,
            },
            {
                "id": "ccccccccccc",
                "title": "Third Entry",
                "duration": 300,
                "uploader": "Channel C",
                "url": "https://www.youtube.com/watch?v=ccccccccccc",
            },
        ],
    }
    info.update(overrides)
    return info
