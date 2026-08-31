from sqlalchemy import Column, Integer, String, ForeignKey

from app.database import Base


class TaskFile(Base):
    """多文件任务的输入文件关联表。

    单文件任务（v1.1.3 及之前）不写此表，通过 tasks.input_path 读取主文件。
    多文件任务（v1.2.0+）在此表中记录所有输入文件（seq 0..N-1）。
    """
    __tablename__ = "task_files"

    id                = Column(Integer, primary_key=True, autoincrement=True)
    task_id           = Column(String(36), ForeignKey("tasks.task_id"), nullable=False, index=True)
    file_id           = Column(String(64), nullable=False)
    input_path        = Column(String(512), nullable=False)
    original_filename = Column(String(256), nullable=False)
    file_size         = Column(Integer, nullable=False)
    seq               = Column(Integer, nullable=False)       # 上传顺序，0 起
    kind              = Column(String(16), nullable=False)    # video / audio / image / subtitle