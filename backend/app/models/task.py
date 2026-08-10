from sqlalchemy import Column, Integer, String, DateTime, Text, ForeignKey
from app.database import Base
from datetime import datetime, UTC


class Task(Base):
    __tablename__ = "tasks"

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
