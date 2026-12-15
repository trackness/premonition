import sqlite3
from collections.abc import Sequence

from fastapi import APIRouter, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.db import ReadSessionDep, SessionDep
from app.owners import schemas
from app.owners.models import Owner, Pet
from app.problems import error_responses

router = APIRouter(prefix="/api/owners", tags=["owners"])


@router.post(
    "",
    status_code=201,
    response_model=schemas.Owner,
    responses=error_responses(422, 409),
)
def create_owner(body: schemas.OwnerCreate, session: SessionDep) -> Owner:
    owner = Owner(name=body.name, pets=[Pet(**pet.model_dump()) for pet in body.pets])
    try:
        with session.begin():
            session.add(owner)
    except IntegrityError as error:
        if (
            isinstance(error.orig, sqlite3.IntegrityError)
            and error.orig.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE"
        ):
            raise HTTPException(
                409, "An owner with this name already exists."
            ) from error
        raise
    return owner


@router.get("", response_model=list[schemas.Owner])
def list_owners(session: ReadSessionDep) -> Sequence[Owner]:
    return session.scalars(
        select(Owner).options(selectinload(Owner.pets)).order_by(Owner.id)
    ).all()
