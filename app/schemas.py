from pydantic import BaseModel
from typing import Optional, Any

class ExtractResponse(BaseModel):
    status: str
    task_id: Optional[str] = None
    message: Optional[str] = None
    check_status_url: Optional[str] = None
    download_url: Optional[str] = None

class TaskStatusResponse(BaseModel):
    task_id: str
    status: str
    result: Optional[Any] = None
    download_url: Optional[str] = None

class CleanupResponse(BaseModel):
    status: str
    deleted_files: int
    message: str
