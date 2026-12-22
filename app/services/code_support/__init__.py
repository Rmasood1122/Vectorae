"""Code-grounded support agents: answers come only from documents generated from source.

See answer.py for the guard order and reader.py for what is never read.
"""

from app.services.code_support.channels import Channel
from app.services.code_support.service import CodeSupportService, Turn

__all__ = ["Channel", "CodeSupportService", "Turn"]
