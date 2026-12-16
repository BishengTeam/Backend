"""domain/content 公开入口。"""

from app.domain.content.src.model.activity import Activity, ActivityRegistration, ActivityReminder
from app.domain.content.src.model.admin_notification import AdminNotification
from app.domain.content.src.model.agreement import Agreement
from app.domain.content.src.model.agreement_template import (
    AGREEMENT_TEMPLATE_TYPES,
    AgreementAcceptance,
    AgreementTemplate,
)
from app.domain.content.src.model.banner import Banner
from app.domain.content.src.model.document_resource import DocumentResource
from app.domain.content.src.model.gzh_article import GzhArticle
from app.domain.content.src.model.popup import Popup
from app.domain.content.src.model.share_poster import SharePoster
from app.domain.content.src.model.ticket import Ticket
from app.domain.content.src.model.training import Training
from app.domain.content.src.model.zone import Zone

__all__ = [
    "Activity",
    "ActivityRegistration",
    "ActivityReminder",
    "AdminNotification",
    "Agreement",
    "AGREEMENT_TEMPLATE_TYPES",
    "AgreementAcceptance",
    "AgreementTemplate",
    "Banner",
    "DocumentResource",
    "GzhArticle",
    "Popup",
    "SharePoster",
    "Ticket",
    "Training",
    "Zone",
]
