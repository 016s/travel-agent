"""国内旅游助理:只规划中国境内的行程,用户想去境外时友好说明并推荐国内去处。

模型怎么回应由提示词引导,这里只确认引导到位;真实模型的表现靠手动验证。
"""

from fakes import ScriptedChatModel

from test_chat_api import make_client, teardown_function  # noqa: F401
from test_itinerary_api import post_chat


def system_prompt() -> str:
    fake = ScriptedChatModel(["好"])
    post_chat(make_client(fake), "我想去东京玩三天")
    return fake.calls[0][0].content


def test_the_assistant_is_told_to_plan_only_inside_china():
    prompt = system_prompt()

    assert "只规划中国境内" in prompt
    assert "港澳台" in prompt


def test_for_an_overseas_request_the_assistant_is_told_to_decline_politely_and_suggest_domestic_places():
    prompt = system_prompt()

    assert "境外" in prompt and "只支持国内" in prompt
    assert "推荐" in prompt  # 不是一句拒绝了事


def test_the_prompt_no_longer_tells_the_model_to_plan_overseas_trips_from_its_own_knowledge():
    prompt = system_prompt()

    assert "境外时,用你自己的知识规划" not in prompt
    assert "出境行程" not in prompt
