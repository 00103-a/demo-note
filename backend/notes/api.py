"""The authenticated workspace API. Bodies and error responses have explicit contracts."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from notes.folders import FolderService
from notes.schemas import Snapshot
from notes.service import NoteService

EMPTY = {"version": 1, "document": {"type": "doc", "content": [{"type": "paragraph"}]}}


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FolderCreate(Body):
    name: str
    parent_id: UUID | None = None


class FolderPatch(Body):
    name: str | None = None
    parent_id: UUID | None = None

    @model_validator(mode="after")
    def validate_name(self):
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name may not be null")
        return self


class NoteCreate(Body):
    title: str = "未命名笔记"
    folder_id: UUID | None = None


class NotePatch(Body):
    title: str | None = None
    folder_id: UUID | None = None

    @model_validator(mode="after")
    def validate_title(self):
        if "title" in self.model_fields_set and self.title is None:
            raise ValueError("title may not be null")
        return self


class Save(Body):
    expected_revision: Annotated[StrictInt, Field(ge=1, lt=2**63 - 1)]
    snapshot: dict
    request_id: UUID | None = None


class Receipt(BaseModel):
    id: str
    request_id: str
    revision: int | None
    current_revision: int
    replayed: bool | None = None


class Confirm(Body):
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")


class FolderInfo(BaseModel):
    id: str
    parent_id: str | None
    name: str


class NoteInfo(BaseModel):
    id: str
    folder_id: str | None
    title: str


class Navigation(BaseModel):
    folders: list[FolderInfo]
    notes: list[NoteInfo]


class Preview(Navigation):
    confirmation: str
    folder_count: int
    note_count: int


class Deleted(BaseModel):
    folder_count: int
    note_count: int


class NoteContent(NoteInfo):
    snapshot: Snapshot
    revision: int
    created_at: str
    updated_at: str


def workspace_router(notes: NoteService) -> APIRouter:
    api = APIRouter(prefix="/api")
    folders = FolderService(notes.sessions)

    @api.get("/navigation", response_model=Navigation)
    def navigation():
        return notes.navigation()

    @api.post("/folders", response_model=FolderInfo, status_code=201)
    def create_folder(body: FolderCreate):
        data = body.model_dump(mode="json")
        return folders.create(data["name"], data["parent_id"])

    @api.patch("/folders/{folder_id}", response_model=FolderInfo)
    def patch_folder(folder_id: UUID, body: FolderPatch):
        return folders.patch(str(folder_id), body.model_dump(mode="json", exclude_unset=True))

    @api.get("/folders/{folder_id}/deletion-preview", response_model=Preview)
    def preview(folder_id: UUID):
        return folders.preview(str(folder_id))

    @api.post("/folders/{folder_id}/delete", response_model=Deleted)
    def delete_folder(folder_id: UUID, body: Confirm):
        return folders.delete(str(folder_id), body.confirmation)

    @api.post("/notes", response_model=NoteContent, status_code=201)
    def create_note(body: NoteCreate):
        data = body.model_dump(mode="json")
        return notes.create(data["title"], EMPTY, data["folder_id"])

    @api.get("/notes/{note_id}", response_model=NoteContent)
    def read_note(note_id: UUID):
        return notes.read(str(note_id))

    @api.patch("/notes/{note_id}", response_model=NoteInfo)
    def patch_note(note_id: UUID, body: NotePatch):
        return notes.patch(str(note_id), body.model_dump(mode="json", exclude_unset=True))

    @api.put("/notes/{note_id}/content", response_model=NoteContent | Receipt)
    def save_note(note_id: UUID, body: Save):
        if body.request_id:
            return notes.save(
                str(note_id), str(body.request_id), body.expected_revision, body.snapshot
            )
        return notes.update(str(note_id), body.expected_revision, body.snapshot)

    @api.get("/notes/{note_id}/saves/{request_id}", response_model=Receipt)
    def save_receipt(note_id: UUID, request_id: UUID):
        return notes.save_receipt(str(note_id), str(request_id))

    @api.post("/notes/{note_id}/saves/{request_id}/ack", status_code=204)
    def acknowledge_save(note_id: UUID, request_id: UUID):
        notes.acknowledge_save(str(note_id), str(request_id))

    @api.delete("/notes/{note_id}", status_code=204)
    def delete_note(note_id: UUID):
        notes.delete(str(note_id))

    return api
