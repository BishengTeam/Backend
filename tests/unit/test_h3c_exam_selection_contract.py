import pytest
from pydantic import ValidationError

from app.schemas.h3c_registration import H3cOrderCreate


def base_payload():
    return dict(
        batch_id=1,
        registration_type="full",
        candidate_name="测试考生",
        gender="男",
        candidate_idcard="11010519491231002X",
        school="测试学校",
        address="测试地址",
        phone="13800138000",
        email="candidate@example.com",
        education="本科",
        first_name_en="Test",
        last_name_en="Candidate",
    )


def test_exam_selection_is_optional_for_backward_compatible_registration():
    payload = H3cOrderCreate(**base_payload())
    assert payload.exam_schedule_id is None
    assert payload.exam_slot_id is None
    assert payload.exam_date is None


def test_complete_exam_selection_is_accepted_at_registration():
    payload = H3cOrderCreate(
        **base_payload(),
        exam_schedule_id=11,
        exam_slot_id=22,
        exam_date="2026-12-31",
    )
    assert payload.exam_schedule_id == 11
    assert payload.exam_slot_id == 22
    assert str(payload.exam_date) == "2026-12-31"


@pytest.mark.parametrize(
    "selection",
    [
        {"exam_schedule_id": 11},
        {"exam_slot_id": 22},
        {"exam_date": "2026-12-31"},
        {"exam_schedule_id": 11, "exam_date": "2026-12-31"},
    ],
)
def test_partial_exam_selection_is_rejected(selection):
    with pytest.raises(ValidationError, match="请完整选择考试时间"):
        H3cOrderCreate(**base_payload(), **selection)
