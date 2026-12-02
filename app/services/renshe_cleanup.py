"""Idempotent batch-level retention cleanup for human-resources data."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, func, select, update

from app.adapter.database import get_db_ctx
from app.domain.order.src.index import Order
from app.domain.plan.src.index import Plan
from app.domain.renshe.src.index import (
    RensheApplication,
    RensheApplicationVersion,
    RensheAuditLog,
    RensheCleanupRun,
    RensheExportItem,
    RensheExportJob,
    RensheExportVolume,
    RensheMaterial,
    RensheRefundRequest,
    RensheReview,
    RensheReviewCorrection,
)
from app.integrations.renshe_storage import RensheObjectStorage
from app.port.config import settings
from app.port.exceptions import ConflictException, NotFoundException
from app.schemas.renshe import RensheCleanupRunResponse
from app.services.renshe_source import delete_unreferenced_source_keys, draft_source_keys
from app.utils.audit import redact_sensitive_text
from app.services.renshe_project import is_renshe_plan


logger = logging.getLogger(__name__)
ACTIVE_REFUND_STATUSES = ("requested", "approved", "processing", "failed")
ACTIVE_EXPORT_STATUSES = ("queued", "running")


class RensheCleanupService:
    def __init__(self, storage: RensheObjectStorage | None = None) -> None:
        self.storage = storage or RensheObjectStorage()

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    async def list_runs(self, plan_id: int) -> list[RensheCleanupRunResponse]:
        async with get_db_ctx() as db:
            plan = await db.get(Plan, plan_id)
            if not await is_renshe_plan(db, plan):
                raise NotFoundException("人社报名批次")
            rows = (
                await db.execute(
                    select(RensheCleanupRun)
                    .where(RensheCleanupRun.plan_id == plan_id)
                    .order_by(RensheCleanupRun.run_no.desc())
                )
            ).scalars().all()
            return [RensheCleanupRunResponse.model_validate(row) for row in rows]

    async def retry_run(
        self, *, run_id: int, super_admin_id: int
    ) -> RensheCleanupRunResponse:
        async with get_db_ctx() as db:
            run = await db.scalar(
                select(RensheCleanupRun)
                .where(RensheCleanupRun.id == run_id)
                .with_for_update()
            )
            if run is None:
                raise NotFoundException("人社批次清理任务")
            if run.status != "failed":
                raise ConflictException("只有失败的清理任务可以重试")
            now = self._now()
            if await self._active_refund_count(db, run.plan_id):
                run.status = "paused"
                run.paused_reason = "active_refunds"
                run.due_at = now + timedelta(
                    days=settings.RENSHE_CLEANUP_RETENTION_DAYS
                )
            else:
                run.status = "scheduled"
                run.paused_reason = None
                run.due_at = now
            run.started_at = None
            run.finished_at = None
            run.heartbeat_at = None
            run.retry_count += 1
            run.last_error = None
            db.add(
                RensheAuditLog(
                    actor_type="admin",
                    actor_id=super_admin_id,
                    action="cleanup.retry",
                    object_type="cleanup_run",
                    object_id=run.id,
                    result="succeeded",
                    summary={"plan_id": run.plan_id, "retry_count": run.retry_count},
                )
            )
            await db.commit()
            await db.refresh(run)
            return RensheCleanupRunResponse.model_validate(run)

    async def process_next_run(self) -> bool:
        await self._recover_stale_runs()
        resumed = await self._resume_one_paused_run()
        run_id = await self._claim_due_run()
        if run_id is None:
            return resumed
        heartbeat = asyncio.create_task(self._heartbeat_loop(run_id))
        try:
            await self._run_claimed_cleanup(run_id)
        except Exception as exc:
            logger.error(
                "human-resources cleanup failed: run_id=%s exception_type=%s",
                run_id,
                type(exc).__name__,
            )
            await self._mark_failed(run_id, exc)
        finally:
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass
        return True

    async def _resume_one_paused_run(self) -> bool:
        async with get_db_ctx() as db:
            active_refund_exists = exists(
                select(RensheRefundRequest.id)
                .join(
                    RensheApplication,
                    RensheApplication.id == RensheRefundRequest.application_id,
                )
                .where(
                    RensheApplication.plan_id == RensheCleanupRun.plan_id,
                    RensheRefundRequest.status.in_(ACTIVE_REFUND_STATUSES),
                )
            )
            run = await db.scalar(
                select(RensheCleanupRun)
                .where(
                    RensheCleanupRun.status == "paused",
                    ~active_refund_exists,
                    ~exists(select(Order.id).where(Order.plan_id == RensheCleanupRun.plan_id,
                        Order.payment_channel == "bank_transfer",
                        Order.offline_status.in_(("under_review", "returned", "exception")))),
                )
                .order_by(RensheCleanupRun.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if run is None:
                return False
            now = self._now()
            run.status = "scheduled"
            run.paused_reason = None
            run.due_at = now + timedelta(
                days=settings.RENSHE_CLEANUP_RETENTION_DAYS
            )
            run.rebase_count += 1
            plan = await db.get(Plan, run.plan_id)
            if plan is not None:
                plan.cleanup_due_at = run.due_at
            db.add(
                RensheAuditLog(
                    actor_type="system",
                    actor_id=None,
                    action="cleanup.rebase",
                    object_type="cleanup_run",
                    object_id=run.id,
                    result="succeeded",
                    summary={"plan_id": run.plan_id, "rebase_count": run.rebase_count},
                )
            )
            await db.commit()
            return True

    async def _claim_due_run(self) -> int | None:
        now = self._now()
        async with get_db_ctx() as db:
            # Inspect the due queue in bounded pages.  A cleanup run can be
            # temporarily blocked by an active export (or skipped because a
            # concurrent worker claimed it); returning immediately for that
            # first row would starve every later batch indefinitely.  Keep a
            # stable set of inspected IDs and continue to the next page so a
            # worker can make progress elsewhere in the queue.
            page_size = 100
            inspected_ids: set[int] = set()
            while True:
                queue_stmt = select(
                    RensheCleanupRun.id, RensheCleanupRun.plan_id
                ).where(
                    RensheCleanupRun.status == "scheduled",
                    RensheCleanupRun.due_at <= now,
                )
                if inspected_ids:
                    queue_stmt = queue_stmt.where(
                        ~RensheCleanupRun.id.in_(inspected_ids)
                    )
                candidates = (
                    await db.execute(
                        queue_stmt
                        .order_by(RensheCleanupRun.due_at, RensheCleanupRun.id)
                        .limit(page_size)
                    )
                ).all()
                if not candidates:
                    return None

                for run_id, plan_id in candidates:
                    inspected_ids.add(run_id)

                    # Serialize the claim with batch finalization/export
                    # workers.  Re-lock the run after taking the plan lock so
                    # a concurrent worker cannot claim the same row.
                    plan = await db.scalar(
                        select(Plan).where(Plan.id == plan_id).with_for_update()
                    )
                    if plan is None:
                        # 批次已不存在（历史数据存在无 plan 外键的孤儿清理任务）。
                        # 直接判失败移出队列；抛异常会让同一行每 5 秒重试一次、
                        # 永远卡在队首，并让后面的批次全部得不到处理。
                        orphan = await db.scalar(
                            select(RensheCleanupRun)
                            .where(
                                RensheCleanupRun.id == run_id,
                                RensheCleanupRun.status == "scheduled",
                            )
                            .with_for_update(skip_locked=True)
                        )
                        if orphan is not None:
                            orphan.status = "failed"
                            orphan.finished_at = now
                            orphan.last_error = "plan_missing"
                            await db.commit()
                        continue
                    run = await db.scalar(
                        select(RensheCleanupRun)
                        .where(
                            RensheCleanupRun.id == run_id,
                            RensheCleanupRun.status == "scheduled",
                            RensheCleanupRun.due_at <= now,
                        )
                        .with_for_update(skip_locked=True)
                    )
                    if run is None:
                        continue
                    if await self._active_refund_count(db, run.plan_id):
                        run.status = "paused"
                        run.paused_reason = "active_refunds"
                        await db.commit()
                        # Do not let a refund-blocked batch starve later
                        # batches either.  Its paused run will be rebased by
                        # _resume_one_paused_run once the refund settles.
                        continue
                    if await self._active_export_count(db, run.plan_id):
                        continue
                    run.status = "running"
                    run.started_at = now
                    run.heartbeat_at = now
                    run.finished_at = None
                    run.last_error = None
                    await db.commit()
                    return run.id

    async def _run_claimed_cleanup(self, run_id: int) -> None:
        async with get_db_ctx() as db:
            run = await db.get(RensheCleanupRun, run_id)
            if run is None or run.status != "running":
                raise ConflictException("清理任务未处于运行状态")
            application_ids = list(
                (
                    await db.execute(
                        select(RensheApplication.id).where(
                            RensheApplication.plan_id == run.plan_id
                        )
                    )
                ).scalars().all()
            )
            material_rows = (
                await db.execute(
                    select(
                        RensheMaterial.id,
                        RensheMaterial.storage_key,
                        RensheMaterial.source_storage_key,
                    ).where(
                        RensheMaterial.application_id.in_(application_ids),
                        # A failed run may already have marked a material
                        # deleted while retaining its source key.  Include
                        # that row on retry so the source object is not lost
                        # from the cleanup work set.
                        (
                            RensheMaterial.is_deleted.is_(False)
                            | RensheMaterial.source_storage_key.is_not(None)
                        ),
                    )
                )
            ).all() if application_ids else []
            volume_rows = (
                await db.execute(
                    select(RensheExportVolume.id, RensheExportVolume.storage_key)
                    .join(
                        RensheExportJob,
                        RensheExportJob.id == RensheExportVolume.job_id,
                    )
                    .where(
                        RensheExportJob.plan_id == run.plan_id,
                        RensheExportVolume.storage_key.is_not(None),
                    )
                )
            ).all()
            storage_keys = [
                row.storage_key
                for row in (*material_rows, *volume_rows)
                if row.storage_key
            ]
            source_keys = [
                row.source_storage_key
                for row in material_rows
                if row.source_storage_key
            ]
            material_ids = [row.id for row in material_rows]
            # Include uploads saved before the first submitted version. Remove
            # these while their draft references are still available on retries.
            drafts = (await db.execute(select(RensheApplication.draft_data).where(
                RensheApplication.id.in_(application_ids)))).scalars().all() if application_ids else []
            draft_keys = set().union(*(draft_source_keys(data) for data in drafts)) if drafts else set()

        # Uploaded draft files are application-specific; submitted copies have
        # independent version-owned object keys. This retirement is idempotent.
        await self.storage.delete_many(sorted(draft_keys))

        await self.storage.delete_many(storage_keys)

        async with get_db_ctx() as db:
            run = await self._lock_cleanup_mutation_rows(
                db, application_ids=application_ids, run_id=run_id
            )
            if run is None or run.status != "running":
                raise ConflictException("清理任务状态已变化")
            now = self._now()
            if application_ids:
                await db.execute(
                    update(RensheMaterial)
                    .where(RensheMaterial.application_id.in_(application_ids))
                    .values(
                        is_deleted=True,
                        deleted_at=now,
                        original_filename="[DELETED]",
                        extension="",
                        content_type="application/octet-stream",
                        sha256="0" * 64,
                    )
                )
                await db.execute(
                    update(RensheApplicationVersion)
                    .where(RensheApplicationVersion.application_id.in_(application_ids))
                    .values(
                        realname_snapshot={},
                        student_snapshot={},
                        form_data={},
                        sensitive_cleared_at=now,
                    )
                )
                await db.execute(
                    update(RensheApplication)
                    .where(RensheApplication.id.in_(application_ids))
                    .values(draft_data=None, sensitive_cleared_at=now)
                )
                await db.execute(
                    update(Order)
                    .where(Order.application_id.in_(application_ids))
                    .values(
                        candidate_name="***",
                        candidate_phone="***",
                        candidate_idcard="***",
                        attachments=None,
                    )
                )
                # Keep the decision/stage timeline but remove free-text
                # review and refund material that may contain PII.  The
                # correction table's reason is non-null by design, so retain
                # an explicit redacted sentinel and the status-only state
                # transition snapshots.
                await db.execute(
                    update(RensheReview)
                    .where(RensheReview.application_id.in_(application_ids))
                    .values(reason="[REDACTED]", required_changes=None)
                )
                await db.execute(
                    update(RensheReviewCorrection)
                    .where(RensheReviewCorrection.application_id.in_(application_ids))
                    .values(reason="[REDACTED]")
                )
                await db.execute(
                    update(RensheRefundRequest)
                    .where(RensheRefundRequest.application_id.in_(application_ids))
                    .values(reason_detail=None, rejection_reason=None, last_error=None)
                )
            if volume_rows:
                await db.execute(
                    update(RensheExportVolume)
                    .where(RensheExportVolume.id.in_([row.id for row in volume_rows]))
                    .values(storage_key=None)
                )
            await db.execute(
                update(RensheExportJob)
                .where(RensheExportJob.plan_id == run.plan_id)
                .values(last_error=None)
            )
            await db.execute(
                update(RensheExportItem)
                .where(RensheExportItem.job_id.in_(
                    select(RensheExportJob.id).where(
                        RensheExportJob.plan_id == run.plan_id
                    )
                ))
                .values(last_error=None)
            )
            await db.execute(
                update(RensheExportVolume)
                .where(RensheExportVolume.job_id.in_(
                    select(RensheExportJob.id).where(
                        RensheExportJob.plan_id == run.plan_id
                    )
                ))
                .values(last_error=None)
            )
            await db.commit()

        # Version-owned rows are now marked deleted but retain their source
        # keys until the storage operation succeeds.  Ignoring only this run's
        # material IDs lets us remove replaced/orphaned profile uploads while
        # preserving a source object selected by the user's current认证资料 or
        # another historical version.  If OSS fails, the run is still
        # ``running`` and _mark_failed records a retryable failure.
        if source_keys:
            await delete_unreferenced_source_keys(
                self.storage,
                source_keys,
                ignored_material_ids=material_ids,
                raise_on_error=True,
            )

        # Detach source references only after the object delete has completed.
        # This preserves the candidate set if a worker crashes between the two
        # operations; the next retry can safely attempt the idempotent delete
        # again.
        async with get_db_ctx() as db:
            run = await self._lock_cleanup_mutation_rows(
                db, application_ids=application_ids, run_id=run_id
            )
            if run is None or run.status != "running":
                raise ConflictException("清理任务状态已变化")
            now = self._now()
            if material_ids:
                await db.execute(
                    update(RensheMaterial)
                    .where(RensheMaterial.id.in_(material_ids))
                    .values(source_storage_key=None)
                )
            run.status = "succeeded"
            run.finished_at = now
            run.heartbeat_at = now
            run.paused_reason = None
            db.add(
                RensheAuditLog(
                    actor_type="system",
                    actor_id=None,
                    action="cleanup.execute",
                    object_type="cleanup_run",
                    object_id=run.id,
                    result="succeeded",
                    summary={
                        "plan_id": run.plan_id,
                        "applications": len(application_ids),
                        "materials": len(material_rows),
                        "export_volumes": len(volume_rows),
                        "source_candidates": len(source_keys),
                    },
                )
            )
            await db.commit()

    @staticmethod
    async def _lock_cleanup_mutation_rows(
        db, *, application_ids: list[int], run_id: int
    ):
        if application_ids:
            await db.execute(
                select(Order.id)
                .where(Order.application_id.in_(application_ids))
                .order_by(Order.application_id, Order.id)
                .with_for_update()
            )
            await db.execute(
                select(RensheApplication.id)
                .where(RensheApplication.id.in_(application_ids))
                .order_by(RensheApplication.id)
                .with_for_update()
            )
        return await db.scalar(
            select(RensheCleanupRun)
            .where(RensheCleanupRun.id == run_id)
            .with_for_update()
        )

    async def _mark_failed(self, run_id: int, exc: Exception) -> None:
        safe_error = redact_sensitive_text(
            f"{type(exc).__name__}: {str(exc)[:1000]}"
        ) or type(exc).__name__
        async with get_db_ctx() as db:
            run = await db.scalar(
                select(RensheCleanupRun)
                .where(RensheCleanupRun.id == run_id)
                .with_for_update()
            )
            if run is None or run.status == "succeeded":
                return
            now = self._now()
            run.status = "failed"
            run.finished_at = now
            run.heartbeat_at = now
            run.last_error = safe_error
            db.add(
                RensheAuditLog(
                    actor_type="system",
                    actor_id=None,
                    action="cleanup.execute",
                    object_type="cleanup_run",
                    object_id=run.id,
                    result="failed",
                    summary={"plan_id": run.plan_id, "error_type": type(exc).__name__},
                )
            )
            await db.commit()

    async def _recover_stale_runs(self) -> None:
        cutoff = self._now() - timedelta(
            seconds=max(60, settings.RENSHE_WORKER_POLL_SECONDS * 12)
        )
        async with get_db_ctx() as db:
            await db.execute(
                update(RensheCleanupRun)
                .where(
                    RensheCleanupRun.status == "running",
                    (
                        RensheCleanupRun.heartbeat_at.is_(None)
                        | (RensheCleanupRun.heartbeat_at < cutoff)
                    ),
                )
                .values(
                    status="failed",
                    finished_at=self._now(),
                    last_error="WorkerHeartbeatLost: 清理工作进程心跳中断",
                )
            )
            await db.commit()

    async def _heartbeat_loop(self, run_id: int) -> None:
        interval = max(5, settings.RENSHE_WORKER_POLL_SECONDS)
        while True:
            await asyncio.sleep(interval)
            async with get_db_ctx() as db:
                await db.execute(
                    update(RensheCleanupRun)
                    .where(
                        RensheCleanupRun.id == run_id,
                        RensheCleanupRun.status == "running",
                    )
                    .values(heartbeat_at=self._now())
                )
                await db.commit()

    @staticmethod
    async def _active_refund_count(db, plan_id: int) -> int:
        refunds = select(func.count()).select_from(RensheRefundRequest).join(
            RensheApplication, RensheApplication.id == RensheRefundRequest.application_id
        ).where(RensheApplication.plan_id == plan_id,
            RensheRefundRequest.status.in_(ACTIVE_REFUND_STATUSES)).scalar_subquery()
        funds = select(func.count()).select_from(Order).where(Order.plan_id == plan_id,
            Order.payment_channel == "bank_transfer",
            Order.offline_status.in_(("under_review", "returned", "exception"))).scalar_subquery()
        return await db.scalar(select(refunds + funds)) or 0

    @staticmethod
    async def _active_export_count(db, plan_id: int) -> int:
        return (
            await db.scalar(
                select(func.count())
                .select_from(RensheExportJob)
                .where(
                    RensheExportJob.plan_id == plan_id,
                    RensheExportJob.status.in_(ACTIVE_EXPORT_STATUSES),
                )
            )
            or 0
        )


async def renshe_cleanup_worker_loop() -> None:
    service = RensheCleanupService()
    while True:
        try:
            processed = await service.process_next_run()
        except Exception as exc:
            logger.error(
                "human-resources cleanup worker iteration failed: exception_type=%s",
                type(exc).__name__,
            )
            processed = False
        if not processed:
            await asyncio.sleep(settings.RENSHE_WORKER_POLL_SECONDS)
