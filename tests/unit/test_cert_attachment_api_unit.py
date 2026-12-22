from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.api.admin.cert_attachment import AttachmentCreate
from app.api.certification_journey import _resolve_plan_id


class FakeDb:
    async def get(self, model, ident):
        return SimpleNamespace(plan_id=99) if ident == 7 else None


@pytest.mark.parametrize("vendor", ["h3c", "nisp"])
async def test_legacy_batch_ids_resolve_to_plan(vendor):
    assert await _resolve_plan_id(FakeDb(), vendor, 7) == 99
    # 批次不存在时不得把数字直接当 Plan ID（否则可能读到其它批次附件）。
    assert await _resolve_plan_id(FakeDb(), vendor, 8) is None


async def test_sangfor_batch_id_is_already_a_plan_id():
    assert await _resolve_plan_id(FakeDb(), "sangfor", 7) == 7


@pytest.mark.parametrize("url", [
    "javascript:alert(1)",
    "https://evil.example/guide.pdf",
    "/api/media/cert-attachments/../secret.pdf",
    "/api/media/cert-attachments/guide.exe",
    "/api/media/guide.pdf",
])
def test_attachment_url_must_be_local_uploaded_material(url):
    with pytest.raises(ValidationError):
        AttachmentCreate(vendor="sangfor", title="材料", file_url=url)


def test_attachment_url_accepts_generated_media_key():
    model = AttachmentCreate(
        vendor="sangfor",
        title="材料",
        file_url="/api/media/cert-attachments/1a2b3c.pdf",
    )
    assert model.file_url.endswith("1a2b3c.pdf")

    # 与 UploadService 白名单共用：gif/mov 等能上传即可挂载，不再出现双份白名单漂移。
    assert AttachmentCreate(
        vendor="sangfor", title="材料", file_url="/api/media/cert-attachments/1a2b3c.gif"
    ).file_url.endswith(".gif")


class _Rows:
    def all(self):
        return []


class _QueryDb:
    def __init__(self):
        self.statement = None

    async def scalars(self, statement):
        self.statement = statement
        return _Rows()


@pytest.mark.asyncio
async def test_renshe_plan_attachments_do_not_inherit_vendor_level_files():
    from app.services.cert_attachment import list_plan_attachments

    renshe = _QueryDb()
    await list_plan_attachments(renshe, "renshe", 7)
    renshe_sql = str(renshe.statement.compile(compile_kwargs={"literal_binds": True}))
    assert "cert_attachment.plan_id = 7" in renshe_sql
    assert "cert_attachment.plan_id IS NULL" not in renshe_sql

    sangfor = _QueryDb()
    await list_plan_attachments(sangfor, "sangfor", 7)
    sangfor_sql = str(sangfor.statement.compile(compile_kwargs={"literal_binds": True}))
    assert "cert_attachment.plan_id = 7" in sangfor_sql
    assert "cert_attachment.plan_id IS NULL" in sangfor_sql
