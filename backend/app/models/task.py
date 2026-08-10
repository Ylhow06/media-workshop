from datetime import datetime, UTC

from sqlalchemy import Column, Integer, String, DateTime, Text, ForeignKey

from app.database import Base


class Task(Base):
    __tablename__ = "tasks"

    id: int
    user_id: int
    task_id: str
    original_filename: str
    file_size: int
    input_path: str
    task_description: str
    operation_type: str | None
    ai_params: str | None
    ffmpeg_command: str | None
    status: str
    error_message: str | None
    result_path: str | None
    result_size: int | None
    created_at: datetime
    completed_at: datetime | None

    id                = Column(Integer, primary_key=True, autoincrement=True)
    user_id           = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    task_id           = Column(String(36), unique=True, nullable=False, index=True)
    original_filename = Column(String(256), nullable=False)
    file_size         = Column(Integer, nullable=False)
    input_path        = Column(String(512), nullable=False)
    task_description  = Column(Text, nullable=False)
    operation_type    = Column(String(32))       # convert_format/trim/adjust_resolution/extract_audio
    ai_params         = Column(Text)             # AI 返回的结构化 JSON
    ffmpeg_command    = Column(Text)             # 后端拼装的完整命令
    status            = Column(String(16), nullable=False, default="pending")
    error_message     = Column(Text)
    result_path       = Column(String(512))
    result_size       = Column(Integer)
    created_at        = Column(DateTime, default=lambda: datetime.now(UTC))
    completed_at      = Column(DateTime)
