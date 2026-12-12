"""Les centres d'intérêt, qui orientent les idées de projet et de sorties."""
import re

from sqlalchemy.orm import Session

from app import models

KEY = "centres_interet"
DEFAULT = "jeux vidéo\ndéveloppement de jeux\nLinux\nauto-hébergement de services"


def get_text(db: Session) -> str:
    setting = db.get(models.Setting, KEY)
    return setting.valeur if setting else DEFAULT


def save_text(db: Session, text: str) -> None:
    db.merge(models.Setting(cle=KEY, valeur=text.strip()))
    db.commit()


def get_list(db: Session) -> list[str]:
    """Un centre d'intérêt par ligne (ou séparés par des points-virgules)."""
    return [i.strip() for i in re.split(r"[\n;]", get_text(db)) if i.strip()]
