from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.session import get_db
from app.models import User
from app.models.application import DocumentType
from app.schemas.document import (
    AnswersRequest, DocumentListResponse, DocumentResponse, GenerateRequest, LLMStatus,
)
from app.services import document_service as service

router = APIRouter(prefix="/documents", tags=["Application Documents"])


@router.get("/status", response_model=LLMStatus)
def status(user: User = Depends(get_current_user)):
    return service.llm_status()


# Plain "def" routes: the AI call blocks, so FastAPI runs them in a worker thread
@router.post("/resume", response_model=DocumentResponse, status_code=201)
def create_resume(data: GenerateRequest, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    return service.generate_resume(db, user, data)


@router.post("/cover-letter", response_model=DocumentResponse, status_code=201)
def create_cover_letter(data: GenerateRequest, user: User = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    return service.generate_cover_letter(db, user, data)


@router.post("/answers", response_model=DocumentResponse, status_code=201)
def create_answers(data: AnswersRequest, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    return service.generate_answers(db, user, data)


@router.get("", response_model=DocumentListResponse)
def list_documents(
    job_id: int | None = None,
    resume_id: int | None = None,
    doc_type: DocumentType | None = None,
    page: int = Query(1, ge=1, le=1000),
    page_size: int = Query(20, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    total, items = service.list_documents(
        db, user, job_id, resume_id, doc_type.value if doc_type else None, page, page_size)
    return DocumentListResponse(total=total, page=page, page_size=page_size, items=items)


@router.get("/{doc_id}", response_model=DocumentResponse)
def read_document(doc_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.get_document(db, user, doc_id)


@router.delete("/{doc_id}", status_code=204)
def delete_document(doc_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> None:
    service.delete_document(db, user, doc_id)