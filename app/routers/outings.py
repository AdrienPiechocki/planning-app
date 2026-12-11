from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app import models, schemas

router = APIRouter(prefix="/api/outings", tags=["Sorties"])


@router.get("/", response_model=list[schemas.OutingOut])
def list_outings(db: Session = Depends(get_db)):
    return db.query(models.Outing).all()


@router.post("/", response_model=schemas.OutingOut, status_code=201)
def create_outing(payload: schemas.OutingCreate, db: Session = Depends(get_db)):
    obj = models.Outing(**payload.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


@router.patch("/{outing_id}", response_model=schemas.OutingOut)
def update_outing(outing_id: int, payload: schemas.OutingCreate, db: Session = Depends(get_db)):
    obj = db.get(models.Outing, outing_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Sortie introuvable")
    for key, value in payload.model_dump().items():
        setattr(obj, key, value)
    db.commit()
    db.refresh(obj)
    return obj


@router.delete("/{outing_id}", status_code=204)
def delete_outing(outing_id: int, db: Session = Depends(get_db)):
    obj = db.get(models.Outing, outing_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Sortie introuvable")
    db.delete(obj)
    db.commit()
