from pydantic import BaseModel, Field

from app.books.service import ProcessingAction
from app.models import BookStatus


class ProcessingActionResult(BaseModel):
    action: ProcessingAction
    book_status: BookStatus | None = Field(description="null when the book was deleted")
    book_deleted: bool
    renders_changed: int
    jobs_changed: int
