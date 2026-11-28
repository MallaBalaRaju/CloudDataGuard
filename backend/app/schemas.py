import re
from typing import Optional
from pydantic import BaseModel, EmailStr, Field, field_validator

_PHONE_PATTERN = re.compile(r"^\+?[\d\s\-()]+$")


class _NormalizedRecordBase(BaseModel):
    """Shared input normalization and validation for record payloads."""

    @field_validator("name", "phone", "category", "data", mode="before", check_fields=False)
    @classmethod
    def strip_text_fields(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("email", mode="before", check_fields=False)
    @classmethod
    def normalize_email(cls, value):
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("phone", check_fields=False)
    @classmethod
    def validate_phone_format(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        if not _PHONE_PATTERN.fullmatch(value) or sum(ch.isdigit() for ch in value) < 7:
            raise ValueError("Phone number must contain valid digits and phone symbols (+, -, spaces, parentheses).")
        return value


class RecordCreate(_NormalizedRecordBase):
    name: str = Field(..., min_length=2, max_length=100, description="Full name of person or document owner")
    email: EmailStr = Field(..., description="Unique email address")
    phone: str = Field(..., min_length=10, max_length=15, description="Unique phone number")
    category: str = Field(..., min_length=2, max_length=50, description="Category classification, e.g., Student, Finance")
    data: str = Field(..., min_length=1, description="Raw data or file content text to be stored")


class RecordUploadMeta(_NormalizedRecordBase):
    name: str = Field(..., min_length=2, max_length=100, description="Full name of person or document owner")
    email: EmailStr = Field(..., description="Unique email address")
    phone: str = Field(..., min_length=10, max_length=15, description="Unique phone number")
    category: str = Field(..., min_length=2, max_length=50, description="Category classification, e.g., Student, Finance")


class RecordUpdate(_NormalizedRecordBase):
    name: Optional[str] = Field(None, min_length=2, max_length=100)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None, min_length=10, max_length=15)
    category: Optional[str] = Field(None, min_length=2, max_length=50)
    data: Optional[str] = Field(None, min_length=1)
