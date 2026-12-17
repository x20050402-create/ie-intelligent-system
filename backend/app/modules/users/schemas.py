from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints


Username = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\s\x00]+$")]
RealName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\x00]+$")]


class UserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: Username
    real_name: RealName


class UserView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    username: str
    real_name: str
    is_admin: bool
    is_active: bool
    must_change_password: bool
    department_id: str


class UserWithPermissions(UserView):
    permissions: dict[str, bool]


class TemporaryPassword(BaseModel):
    temporary_password: str


class UserCreated(UserWithPermissions, TemporaryPassword):
    pass


class PermissionsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    can_view_file: StrictBool = False
    can_download_file: StrictBool = False
    can_upload_file: StrictBool = False
    can_upload_version: StrictBool = False
    can_create_folder: StrictBool = False
    can_rename_move: StrictBool = False
    can_delete_file: StrictBool = False
    can_view_history: StrictBool = False
    can_restore_version: StrictBool = False
    can_query_ai: StrictBool = False
