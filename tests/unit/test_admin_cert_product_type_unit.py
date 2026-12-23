import unittest
from pathlib import Path
from typing import get_args

from pydantic import ValidationError

from app.schemas.admin_cert_product import CertProductCreate, CertProductUpdate, CertType
from app.services.admin_cert_product import TYPE_LABELS


REPO_ROOT = Path(__file__).resolve().parents[2]


def _payload(cert_type: str) -> dict:
    return {
        "type": cert_type,
        "code": "NISP-1",
        "name": "NISP",
        "chinese_name": "NISP 国家信息安全水平考试（一级/二级）",
        "prices": [
            {"user_type": "student", "price_cents": 0},
            {"user_type": "normal", "price_cents": 0},
        ],
    }


class AdminCertProductTypeTests(unittest.TestCase):
    def test_omitted_prices_preserve_reference_data_and_empty_is_explicit(self):
        payload = {key: value for key, value in _payload("h3c").items() if key != "prices"}
        self.assertIsNone(CertProductCreate(**payload).prices)
        self.assertIsNone(CertProductCreate(**payload, prices=None).prices)
        self.assertEqual(CertProductCreate(**payload, prices=[]).prices, [])
        self.assertIsNone(CertProductUpdate(chinese_name="仅更新展示名称").prices)
        self.assertEqual(CertProductUpdate(prices=[]).prices, [])

    def test_product_admin_accepts_all_current_certification_vendors(self):
        expected = {"h3c", "renshe", "nisp", "sangfor"}
        self.assertEqual(set(get_args(CertType)), expected)
        for cert_type in expected:
            self.assertEqual(CertProductCreate(**_payload(cert_type)).type, cert_type)

    def test_product_admin_rejects_unknown_vendor(self):
        with self.assertRaises(ValidationError):
            CertProductCreate(**_payload("unknown"))

    def test_renshe_uses_a_versioned_project_instead_of_generic_manual_codes(self):
        import asyncio
        from app.port.exceptions import BusinessException
        from app.services.admin_cert_product import AdminCertProductService
        with self.assertRaisesRegex(BusinessException, '报考项目接口'):
            asyncio.run(AdminCertProductService().create(CertProductCreate(**_payload('renshe'))))

    def test_stats_and_api_copy_include_new_vendor_types(self):
        service_source = (
            REPO_ROOT / "app/services/admin_cert_product.py"
        ).read_text(encoding="utf-8")
        api_source = (REPO_ROOT / "app/api/admin/cert_products.py").read_text(
            encoding="utf-8"
        )

        self.assertEqual(TYPE_LABELS.get("renshe"), "职业技能等级认证")
        self.assertEqual(TYPE_LABELS.get("nisp"), "NISP 认证")
        self.assertEqual(TYPE_LABELS.get("sangfor"), "深信服认证")
        self.assertIn("nisp / sangfor", api_source)
        self.assertIn("type: CertType | None", api_source)
        self.assertIn('TYPE_LABELS: dict[str, str]', service_source)


if __name__ == "__main__":
    unittest.main()
