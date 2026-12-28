"""Drafts: news waiting for approval, kept in data/drafts (never committed)."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from scripts.publish_telegram import Story
from src.models import ContentArtifact, ContentBlock, ContentItem

LANGUAGE = "en"
ID_FORMAT = "%Y-%m-%d-%H%M"
KEEP_DAYS = 7  # how long finished drafts stay, so discarded stories do not come back


class Draft(BaseModel):
    id: str  # when it was written, in ID_FORMAT
    total_fetched: int
    items: list[ContentItem]
    discarded: list[int] = Field(default_factory=list)
    status: Literal["review", "published", "discarded"] = "review"
    slug: str | None = None  # address of the published page
    # Telegram message IDs of the review chat
    messages: dict[int, int] = Field(default_factory=dict)  # item index -> message
    control: int | None = None
    prompts: dict[int, tuple[int, str]] = Field(default_factory=dict)  # question -> item index, field

    @property
    def time(self) -> datetime:
        return datetime.strptime(self.id, ID_FORMAT).replace(tzinfo=timezone.utc)

    @property
    def kept(self) -> list[ContentItem]:
        return [item for index, item in enumerate(self.items) if index not in self.discarded]

    def artifact(self, index: int) -> ContentArtifact:
        return self.items[index].processing.artifacts[LANGUAGE]

    def _block(self, index: int, field: str) -> ContentBlock | None:
        blocks = self.artifact(index).blocks
        return next((block for block in blocks if block.primary == (field == "summary")), None)

    def text(self, index: int, field: str) -> str:
        if field == "title":
            return self.artifact(index).title
        block = self._block(index, field)
        return block.content if block else ""

    def edit(self, index: int, field: str, text: str) -> None:
        """Replace the title, summary or background; an empty background is removed."""
        artifact, block = self.artifact(index), self._block(index, field)
        if field == "title":
            artifact.title = text
        elif not text:
            artifact.blocks = [other for other in artifact.blocks if other is not block]
        elif block:
            block.content = text
        else:
            artifact.blocks.append(
                ContentBlock(id=field, title=field.title(), content=text, primary=field == "summary")
            )

    def stories(self) -> list[Story]:
        return [
            Story("", self.text(index, "title"), str(item.url), self.text(index, "summary"))
            for index, item in enumerate(self.items)
        ]


def save(directory: Path, draft: Draft) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{draft.id}.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(draft.model_dump_json(indent=1), encoding="utf-8")
    temporary.replace(path)


def load_all(directory: Path) -> list[Draft]:
    """Every draft, oldest first."""
    return [Draft.model_validate_json(path.read_text(encoding="utf-8")) for path in sorted(directory.glob("*.json"))]


def remove_old(directory: Path, now: datetime) -> None:
    for draft in load_all(directory):
        if draft.status != "review" and draft.time < now - timedelta(days=KEEP_DAYS):
            (directory / f"{draft.id}.json").unlink()
