"""Files in contracts (ADR 0019 §2-3): the media types the platform takes."""

MEDIA_TYPES = frozenset(
    {
        "application/pdf",
        "text/plain",
        "text/markdown",
        "text/html",
        "text/csv",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.oasis.opendocument.text",
        "application/rtf",
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
    }
)
