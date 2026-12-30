from fastapi import APIRouter
from app.api.certification_journey import admin_router as certification_journey_router

from app.api.admin.activities import router as activities_router
from app.api.admin.agreements import router as agreements_router
from app.api.admin.agreement_templates import router as agreement_templates_router
from app.api.admin.auth import router as auth_router
from app.api.admin.banners import router as banners_router
from app.api.admin.cert_products import router as cert_products_router
from app.api.admin.cert_exchange import router as cert_exchange_router
from app.api.admin.consultation_groups import router as consultation_groups_router
from app.api.admin.competition import router as competition_legacy_router
from app.api.admin.competitions import router as competitions_router
from app.api.admin.coupons import router as coupons_router
from app.api.admin.deployment_acceptance import router as deployment_acceptance_router
from app.api.admin.jobs import router as jobs_router
from app.api.admin.courses import router as courses_router
from app.api.admin.classroom_bank import router as classroom_bank_router
from app.api.admin.classrooms import router as classrooms_router
from app.api.admin.course_uploads import router as course_uploads_router
from app.api.admin.documents import router as documents_router
from app.api.admin.gzh_articles import router as gzh_articles_router
from app.api.offline_payment import admin_router as offline_payment_router
from app.api.admin.orders import router as orders_router
from app.api.admin.points_mall import router as points_mall_router
from app.api.admin.popups import router as popups_router
from app.api.admin.share_posters import router as share_posters_router
from app.api.admin.nisp import router as nisp_router
from app.api.admin.notifications import router as notifications_router
from app.api.admin.plans import router as plans_router
from app.api.admin.reviews import router as reviews_router
from app.api.admin.prices import router as prices_router
from app.api.admin.quiz import router as quiz_router
from app.api.admin.quiz_review import router as quiz_review_router
from app.api.admin.recycle_bin import router as recycle_bin_router
from app.api.admin.renshe import router as renshe_router
from app.api.admin.settings import router as settings_router
from app.api.admin.statistics import router as statistics_router
from app.api.admin.system_updates import router as system_updates_router
from app.api.admin.h3c import router as h3c_router
from app.api.admin.sangfor import router as sangfor_router
from app.api.admin.tickets import router as tickets_router
from app.api.admin.training import router as training_router
from app.api.admin.upload import router as upload_router
from app.api.admin.users import router as users_router
from app.api.videoweb import admin_router as videoweb_router
from app.api.admin.zones import router as zones_router
from app.api.admin.exam_schedule import router as exam_schedule_router
from app.api.admin.exam_schedule import holiday_router
from app.api.admin.cert_attachment import router as cert_attachment_router

router = APIRouter(prefix="/admin")
router.include_router(certification_journey_router)
router.include_router(activities_router)
router.include_router(recycle_bin_router)
router.include_router(auth_router)
router.include_router(banners_router)
router.include_router(cert_products_router)
router.include_router(cert_exchange_router)
router.include_router(consultation_groups_router)
router.include_router(users_router)
router.include_router(offline_payment_router)
router.include_router(orders_router)
router.include_router(points_mall_router)
router.include_router(nisp_router)
router.include_router(reviews_router)
router.include_router(courses_router)
router.include_router(classroom_bank_router)
router.include_router(classrooms_router)
router.include_router(course_uploads_router)
router.include_router(documents_router)
router.include_router(plans_router, prefix="/certifications")
router.include_router(jobs_router)
router.include_router(prices_router)
router.include_router(quiz_router)
router.include_router(quiz_review_router)
router.include_router(renshe_router)
router.include_router(zones_router)
router.include_router(gzh_articles_router)
router.include_router(popups_router)
router.include_router(share_posters_router)
router.include_router(coupons_router)
router.include_router(deployment_acceptance_router)
router.include_router(agreements_router)
router.include_router(agreement_templates_router)
router.include_router(tickets_router)
router.include_router(notifications_router)
router.include_router(statistics_router)
router.include_router(system_updates_router)
router.include_router(h3c_router)
router.include_router(sangfor_router)
router.include_router(settings_router)
router.include_router(competition_legacy_router)
router.include_router(competitions_router)
router.include_router(training_router)
router.include_router(upload_router)
router.include_router(videoweb_router)

router.include_router(exam_schedule_router)
router.include_router(holiday_router)
router.include_router(cert_attachment_router)
