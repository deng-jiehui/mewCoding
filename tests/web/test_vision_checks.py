"""不读取用户文件的视觉回归样本和严格结果检查。"""

import base64
import io

from PIL import Image

from mewcode.web.assistant import Chat, sanitize_image


def test_generated_cases_exercise_the_real_upload_contract():
    from mewcode.web.vision_checks import visual_cases

    cases = visual_cases()
    assert {len(case.images) for case in cases} == {1, 2}
    assert len(cases) == 3
    for case in cases:
        chat = Chat.model_validate(case.request())
        assert chat.temporary and chat.search == "off" and not chat.conversation_id
        assert len(chat.images) == len(set(chat.images))
        assert not any(digit.isdecimal() for digit in chat.message)
        for picture in chat.images:
            clean = sanitize_image(picture)
            data = base64.b64decode(clean.partition(",")[2])
            with Image.open(io.BytesIO(data)) as img:
                assert img.width >= 480 and img.height >= 300
                assert len(img.getcolors(1_000_000)) > 20


def test_visual_answers_need_content_and_an_isolated_session():
    from mewcode.web.vision_checks import visual_cases

    for case, valid, wrong in zip(
        visual_cases(), ("4", "B 38", "C, 8"), ("3", "A 38", "C 9"), strict=True
    ):
        assert case.passed({"answer": valid + "。", "conversation_id": None})
        assert not case.passed({"answer": wrong, "conversation_id": None})
        assert not case.passed({"answer": valid + " 或其他", "conversation_id": None})
        assert not case.passed({"answer": valid, "conversation_id": "session"})
        assert not case.passed({"answer": valid})
