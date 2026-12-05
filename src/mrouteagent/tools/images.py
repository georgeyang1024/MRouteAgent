"""view_image: open an image of the conversation by its id (ADR 0053),
or open a local image file by path and register it as an attachment (ADR 0091).

A model that can see images gets the image itself back, carried with the tool
result; any other model gets the text recognised in it on this machine (OCR).
No model is called and no question is asked. The tool exists only in turns
with the image switch on.
"""

from __future__ import annotations

from .. import ocr
from ..attachments import ID_RE, MAX_BYTES, ImageError
from .base import Tool, ToolContext, ToolError, ToolResult
from .fs import resolve_path

NAME = "view_image"

DESCRIPTION = (
    "Look at an image of this conversation that you have only as a placeholder line `[image #<id> ...]` "
    "(e.g. after the history was compacted, or because you cannot see images), by its id, e.g. "
    "1200x675_3f9a1c0b7d2e4a51.png; or open an image file of the working directory by its `path` "
    "(relative paths resolve against the working directory, absolute ones are taken as they are; "
    "the file must be a PNG, JPEG or WebP up to 10 MB and is registered as an attachment, the same "
    "content stored only once). Do not call it for an image you can already see — one shown after a "
    "caption `Image #<id>:`; read that one directly. If you can see images you get the image itself; "
    "otherwise you get the text recognised in it (OCR), which has no graphics, colours or layout. "
    "Give exactly one of `id` or `path`, never both and never neither. One image per call."
)


async def view_image(args: dict, ctx: ToolContext) -> str | ToolResult:
    images = ctx.images
    if images is None or not images.on:
        raise ToolError("Images are off in this session.")

    # Exactly one of id or path must be provided
    has_id = "id" in args and args.get("id") is not None
    has_path = "path" in args and args.get("path") is not None
    if has_id == has_path:  # both True or both False
        raise ToolError("Provide exactly one of `id` or `path`, not both and not neither.")

    if has_id:
        # Existing behavior: open by attachment id
        image_id = str(args.get("id") or "").strip().lstrip("#")
        if not ID_RE.match(image_id):
            raise ToolError(f"Not an image id: {image_id!r}. Ids look like 1200x675_3f9a1c0b7d2e4a51.png "
                            "(<width>x<height>_<hash>.<format>): take it from the caption `Image #<id>:` "
                            "or the placeholder `[image #<id> ...]`.")
    else:
        # New behavior: open by file path (ADR 0091)
        path_str = str(args.get("path") or "").strip()
        if not path_str:
            raise ToolError("Path must not be empty.")
        path = resolve_path(ctx.cwd, path_str)
        if not path.exists():
            raise ToolError(f"File not found: {path}")
        if path.is_dir():
            raise ToolError(f"{path} is a directory, not a file.")
        if path.stat().st_size > MAX_BYTES:  # the store's own limit, checked before the read
            raise ToolError(f"an image may be at most {MAX_BYTES // (1024 * 1024)} MB")
        try:
            data = path.read_bytes()
        except OSError as e:
            raise ToolError(f"Cannot read {path}: {e}")
        # Register as an attachment: it checks the format (sniff) and the size
        # once more and keeps the same content only once (ADR 0053)
        try:
            row = images.store.save(data)
        except ImageError as e:
            raise ToolError(str(e)) from None
        image_id = row["id"]

    info = images.info(image_id)
    if info is None:
        raise ToolError(f"Image #{image_id} no longer exists: its file has been deleted.")
    images.link([image_id])
    if images.sees(images.model):
        if image_id in images.visible:  # already in the history it is sent: not again
            return (f"Image #{image_id} is already in view above, after the caption \"Image #{image_id}:\". "
                    f"Read it there; nothing was sent again.")
        return ToolResult(f"Image #{image_id}:", [image_id])
    try:
        return await ocr.read_text(images.store, image_id, info)
    except ocr.OcrError as e:
        raise ToolError(str(e)) from None


VIEW_IMAGE = Tool(
    NAME,
    DESCRIPTION,
    {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The image id, e.g. 1200x675_3f9a1c0b7d2e4a51.png."},
            "path": {"type": "string", "description": "Path to a local image file (relative to working directory or absolute). The file is read, validated, and registered as an attachment."},
        },
        "anyOf": [{"required": ["id"]}, {"required": ["path"]}],
        "not": {"required": ["id", "path"]},
    },
    view_image,
)