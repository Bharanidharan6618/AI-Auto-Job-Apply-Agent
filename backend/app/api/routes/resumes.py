from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.session import get_db
from app.models import User
from app.schemas.profile import ProfileResponse
from app.schemas.resume import ResumeDetail, ResumeResponse
from app.services import resume_service
from app.utils.uploads import read_pdf_upload

router = APIRouter(prefix="/resumes", tags=["Resumes"])


@router.post("", response_model=ResumeResponse, status_code=201)
def upload_resume(
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    data, filename = read_pdf_upload(file)
    return resume_service.create_resume(db, user, data, filename)


@router.get("", response_model=list[ResumeResponse])
def list_resumes(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return resume_service.list_resumes(db, user)


@router.get("/{resume_id}", response_model=ResumeDetail)
def read_resume(
    resume_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    return resume_service.get_resume(db, user, resume_id)


@router.get("/{resume_id}/download")
def download_resume(
    resume_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    resume, path = resume_service.resume_file_path(db, user, resume_id)
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=resume.original_filename,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.put("/{resume_id}", response_model=ResumeResponse)
def replace_resume(
    resume_id: int,
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    data, filename = read_pdf_upload(file)
    return resume_service.replace_resume(db, user, resume_id, data, filename)


@router.delete("/{resume_id}", status_code=204)
def delete_resume(
    resume_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> None:
    resume_service.delete_resume(db, user, resume_id)


@router.post("/{resume_id}/apply-to-profile", response_model=ProfileResponse)
def apply_to_profile(
    resume_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    return resume_service.apply_to_profile(db, user, resume_id)