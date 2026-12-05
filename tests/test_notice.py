# -*- coding: utf-8 -*-
"""notice 单测: 返回码分级/邮件配置解析/SMTP 替身收发/模板渲染/装饰器透传(全程不触网)"""
import argparse
from pathlib import Path

import pytest

from wuxia_autoclaim import config, notice


class _FakeSMTP:
    """SMTP 替身: 记录 host/port/登录/发信, 供断言用什么配置发给了谁、正文长什么样"""
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.calls, self.bodies, self.msgs = host, port, [], [], []
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ehlo(self):
        pass

    def has_extn(self, name):
        return True

    def starttls(self):
        self.calls.append("starttls")

    def login(self, user, pw):
        self.calls.append(("login", user, pw))

    def send_message(self, msg):
        self.calls.append(("send", str(msg["From"]), str(msg["To"]), str(msg["Subject"])))
        self.msgs.append(msg)
        self.bodies.append(msg.get_content())          # set_content 对非 ASCII 用 base64, get_content 解回原文


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    """清掉通知相关环境变量 + 独立数据目录 + SMTP 全部换成替身"""
    monkeypatch.delenv("NOTIC_EMAIL_KEY", raising=False)
    monkeypatch.delenv("NOTIC_EMAIL_TO", raising=False)
    config.set_data_dir(tmp_path)
    _FakeSMTP.instances.clear()
    monkeypatch.setattr(notice.smtplib, "SMTP_SSL", _FakeSMTP)
    monkeypatch.setattr(notice.smtplib, "SMTP", _FakeSMTP)
    yield
    config.set_data_dir(None)


def _last():
    return _FakeSMTP.instances[-1]


def test_ret_code_matches_cli_convention():
    """值与 cli/runner 的退出码一一对应, 且可与裸 int 直接比较"""
    assert notice.RET_CODE.NORMAL.value == 0
    assert notice.RET_CODE.FAILED_SIGN.value == 1
    assert notice.RET_CODE.FAILED_CONFIG.value == 2
    assert notice.RET_CODE.NORMAL == 0


def test_notic_success_is_silent():
    """成功不通知(好消息归 Server酱); 返回码原样透传"""
    assert notice.notic(0) == 0
    assert notice.notic(notice.RET_CODE.NORMAL, command="run") == 0
    assert _FakeSMTP.instances == []


def test_notic_failure_sends_email(monkeypatch):
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")
    assert notice.notic(1, command="run") == 1
    s = _last()
    assert ("login", "100@qq.com", "abcd") in s.calls
    assert ("send", "100@qq.com", "100@qq.com",
            "[wuxia-autoclaim] run 未成功(返回码 1)") in s.calls
    assert s.host == "smtp.qq.com" and s.port == 465   # 服务器按邮箱域名推导


def test_notic_config_and_unknown_code_also_notify(monkeypatch):
    """配置坏了更要报信(邮件不依赖 config.yaml); 未预期返回码兜底也通知"""
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")
    assert notice.notic(2, command="harvest") == 2
    assert notice.notic(9) == 9
    assert len(_FakeSMTP.instances) == 2


def test_notic_without_env_is_noop():
    """没配 NOTIC_EMAIL_KEY: 完全无感, 不抛也不影响返回码"""
    assert notice.notic(1) == 1
    assert notice.notic(2) == 2
    assert _FakeSMTP.instances == []


def test_notic_email_to_override(monkeypatch):
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")
    monkeypatch.setenv("NOTIC_EMAIL_TO", "a@b.cn,c@d.cn")
    notice.notic(1)
    # EmailMessage 会对地址列表规范化(逗号后补空格)
    assert _last().calls[-1] == ("send", "100@qq.com", "a@b.cn, c@d.cn",
                                 "[wuxia-autoclaim] run 未成功(返回码 1)")


def test_send_email_failure_never_raises(monkeypatch):
    """SMTP 挂了只记日志: 不吞返回码、不炸主流程"""
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")

    class _Boom:
        def __init__(self, *a, **k):
            raise OSError("smtp down")
    monkeypatch.setattr(notice.smtplib, "SMTP_SSL", _Boom)
    assert notice.notic(2) == 2


def test_send_email_starttls(monkeypatch):
    """非 465 端口走 STARTTLS(服务器支持时)"""
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd@smtp.qq.com:587")
    notice.notic(1)
    s = _last()
    assert s.host == "smtp.qq.com" and s.port == 587
    assert "starttls" in s.calls


@pytest.mark.parametrize("key, expect", [
    ("100@qq.com:abcd", ("100@qq.com", "abcd", "smtp.qq.com", 465)),
    ("a@163.com:pw", ("a@163.com", "pw", "smtp.163.com", 465)),
    ("100@qq.com:abcd@smtp.ex.cn:994", ("100@qq.com", "abcd", "smtp.ex.cn", 994)),
    ("user:pw@smtp.corp.cn", ("user", "pw", "smtp.corp.cn", 465)),
    ("user:pw@smtp.corp.cn:25", ("user", "pw", "smtp.corp.cn", 25)),
])
def test_parse_email_key_formats(key, expect):
    assert notice._parse_email_key(key) == expect


@pytest.mark.parametrize("key", [
    "123456",            # 没有邮箱
    "100@qq.com",        # 没有授权码
    "100@qq.com:",       # 授权码为空
    "user:pw@",          # 服务器为空
])
def test_parse_email_key_bad(key):
    assert notice._parse_email_key(key) is None


# ---------------------------------------------------------------- 邮件模板

def test_default_body_has_details(monkeypatch):
    """内置默认模板的正文带: 返回码含义/失败角色/日志路径/日志尾"""
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")
    from wuxia_autoclaim.log import setup, log
    setup(str(config.log_file()))
    try:
        log("正文应带上的日志标记行")
        notice.notic(1, command="run", failed_roles=["[甲] 许愿失败: 登录态已失效"],
                     ok_count=0, total=1)
    finally:
        setup(None)
    body = _last().bodies[-1]
    assert "有角色许愿/领取失败" in body
    assert "[甲] 许愿失败: 登录态已失效" in body
    assert "正文应带上的日志标记行" in body          # log_tail 带上了日志末尾
    assert str(config.log_file()) in body
    assert "失败角色明细" in body                    # 条件块: 有失败角色 -> 保留
    assert "异常堆栈" not in body                   # error_stack 空 -> 整段隐藏


def test_default_body_blanks_missing_vars(monkeypatch):
    """没提供 failed_roles/error_stack 的场合(harvest/数据缺失): 置空, 不留花括号"""
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")
    notice.notic(2, command="harvest")
    body = _last().bodies[-1]
    assert "{failed_roles}" not in body and "{error_stack}" not in body
    assert "失败角色明细" not in body and "异常堆栈" not in body   # 空变量的条件块整段丢弃
    assert "配置或数据出问题" in body


def test_custom_template_file(monkeypatch):
    """数据目录 notice-template.html: 首行 Subject/注释剥离/变量替换/拼错的变量与条件块保留"""
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")
    config.notice_template_file().write_text(
        "<!-- 给自己看的注释, 不进邮件 -->\n"
        "Subject: 挂了: {command}({code})\n"
        "\n"
        "<p>失败明细:</p>\n<pre>{failed_roles}</pre>\n"
        "<p>成功 {ok_count}/{total}</p>\n"
        "<p>拼错的 {no_such_var} 原样保留</p>\n"
        "<p>拼错的条件 {?no_such}块{/no_such} 也保留</p>\n", "utf-8")
    notice.notic(1, command="run", failed_roles=["[甲] 挂了1", "[乙] 挂了2"],
                 ok_count=0, total=2)
    s = _last()
    assert ("send", "100@qq.com", "100@qq.com", "挂了: run(1)") in s.calls
    body = s.bodies[-1]
    assert "注释" not in body                          # HTML 注释被剥掉
    assert "[甲] 挂了1" in body and "[乙] 挂了2" in body   # 列表逐项展开
    assert "成功 0/2" in body
    assert "{no_such_var}" in body                      # 不认识的变量原样保留
    assert "{?no_such}块{/no_such}" in body             # 不认识的条件块也原样保留


def test_email_is_html(monkeypatch):
    """邮件按 text/html 发送, 正文是渲染后的 HTML"""
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")
    notice.notic(1, command="run")
    msg = _last().msgs[-1]
    assert msg.get_content_type() == "text/html"
    body = msg.get_content()
    assert "<!DOCTYPE html>" in body and "</html>" in body


def test_variable_values_are_html_escaped(monkeypatch):
    """变量值进正文前转义: 日志/明细里的尖括号不会被邮件客户端当 HTML 渲染"""
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")
    notice.notic(1, failed_roles=["[甲] <登录>失效&见日志"])
    body = _last().bodies[-1]
    assert "<登录>" not in body
    assert "[甲] &lt;登录&gt;失效&amp;见日志" in body


def test_conditional_blocks(monkeypatch):
    """{?变量} 条件块: 变量非空保留整块, 置空丢弃(默认模板靠它隐藏空段落)"""
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")
    config.notice_template_file().write_text(
        "{?failed_roles}<p>明细: {failed_roles}</p>{/failed_roles}"
        "{?total}<p>参与 {total}</p>{/total}\n", "utf-8")
    notice.notic(1, command="harvest")                  # harvest 无角色变量 -> 两块都丢
    assert _last().bodies[-1].strip() == ""
    notice.notic(1, command="run", failed_roles=["甲挂了"], total=1)
    body = _last().bodies[-1]
    assert "明细: 甲挂了" in body and "参与 1" in body


def test_template_without_subject_line(monkeypatch):
    """自定义模板没写 Subject: 行 -> 用默认标题, 正文照常替换"""
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")
    config.notice_template_file().write_text("正文 {command}({code})\n", "utf-8")
    notice.notic(1, command="run")
    assert _last().calls[-1][3] == "[wuxia-autoclaim] run 未成功(返回码 1)"
    assert "正文 run(1)" in _last().bodies[-1]


def test_template_bad_or_empty_falls_back(monkeypatch):
    """模板读不了(非 UTF-8)/空文件 -> 回落内置默认"""
    monkeypatch.setenv("NOTIC_EMAIL_KEY", "100@qq.com:abcd")
    config.notice_template_file().write_bytes(b"\xff\xfe\x00 bad")   # 非 UTF-8
    notice.notic(1)
    assert _last().calls[-1][3] == "[wuxia-autoclaim] run 未成功(返回码 1)"
    config.notice_template_file().write_text("   \n", "utf-8")       # 空文件
    notice.notic(2)
    assert _last().calls[-1][3] == "[wuxia-autoclaim] run 未成功(返回码 2)"


def test_example_template_matches_builtin():
    """仓库示例文件剥掉注释后与内置默认一致(两处模板不许漂移)"""
    example = Path(__file__).resolve().parents[1] / "data" / "notice-template.example.html"
    if not example.exists():                          # pip 安装态下 data/ 不随包走
        pytest.skip("源码树外运行, 没有示例文件")
    stripped = notice._strip_comments(example.read_text("utf-8-sig"))
    assert stripped.strip("\n") == notice.DEFAULT_TEMPLATE.strip("\n")


# ---------------------------------------------------------------- 装饰器

def test_wrapper_notice_passthrough(monkeypatch):
    """装饰后返回码原样透传, notic 拿到 (code, command=子命令名)"""
    seen = []
    monkeypatch.setattr(notice, "notic",
                        lambda code, **kw: seen.append((code, kw)) or code)

    @notice.wrapper_notice
    def cmd_run(args):
        return 1

    assert cmd_run(None) == 1
    assert seen == [(1, {"command": "run"})]


def test_wrapper_notice_systemexit(monkeypatch):
    """select_roles 等抛的 SystemExit: 先通知再原样重抛, 退出码不丢"""
    seen = []
    monkeypatch.setattr(notice, "notic",
                        lambda code, **kw: seen.append(code) or code)

    @notice.wrapper_notice
    def cmd_bind(args):
        raise SystemExit(2)

    with pytest.raises(SystemExit):
        cmd_bind(None)
    assert seen == [2]


def test_wrapper_notice_success_not_notified(monkeypatch):
    """返回 0 也过一道 notic(), 静默与否由 notic 自己决定"""
    seen = []
    monkeypatch.setattr(notice, "notic",
                        lambda code, **kw: seen.append(code) or code)

    @notice.wrapper_notice
    def cmd_harvest(args):
        return 0

    assert cmd_harvest(None) == 0
    assert seen == [0]


def test_wrapper_unpacks_report(monkeypatch):
    """被装饰函数返回 (code, 报告dict): 报告作为附加模板变量传给 notic, 返回码原样"""
    seen = []
    monkeypatch.setattr(notice, "notic",
                        lambda code, **kw: seen.append((code, kw)) or code)

    @notice.wrapper_notice
    def cmd_run(args):
        return 1, {"failed_roles": ["[甲] 挂了"], "ok_count": 0, "total": 1}

    assert cmd_run(None) == 1
    code, kw = seen[-1]
    assert code == 1 and kw["command"] == "run"
    assert kw["failed_roles"] == ["[甲] 挂了"] and kw["total"] == 1


def test_wrapper_exception_sends_stack_and_reraises(monkeypatch):
    """未捕获异常: 附完整堆栈(error_stack)通知后再原样上抛, 控制台行为不变"""
    seen = []
    monkeypatch.setattr(notice, "notic",
                        lambda code, **kw: seen.append((code, kw)) or code)

    @notice.wrapper_notice
    def cmd_run(args):
        raise ValueError("boom")

    with pytest.raises(ValueError):
        cmd_run(None)
    code, kw = seen[-1]
    assert code == 2 and kw["command"] == "run"
    assert "ValueError: boom" in kw["error_stack"]


# ---------------------------------------------------------------- runner 报告

def test_runner_returns_report(monkeypatch):
    """runner.run 返回 (退出码, 报告): 失败角色的完整消息进 failed_roles"""
    from wuxia_autoclaim import runner
    roles = [{"name": "甲", "uin": "100", "area": "一区", "roleid": "r1",
              "cookies": {"skey": "x"}}]
    monkeypatch.setattr(runner.config, "load_roles", lambda: {"roles": roles})
    monkeypatch.setattr(runner.config, "load_config", lambda: {})
    monkeypatch.setattr(runner.config, "apply_env", lambda cfg: set())
    monkeypatch.setattr(runner, "select_roles", lambda data, sel: roles)
    monkeypatch.setattr(runner, "check_roles", lambda data: [])
    monkeypatch.setattr(runner, "safe_run_role",
                        lambda r, cfg, **kw: (False, "[甲] 许愿失败: 登录态失效"))
    args = argparse.Namespace(role="", index=0, gift=0, claim_only=False,
                              no_harvest=True, no_push=True, bind_new=False,
                              channel="", quiet=True)
    code, report = runner.run(args)
    assert code == 1
    assert report["failed_roles"] == ["[甲] 许愿失败: 登录态失效"]
    assert report["ok_count"] == 0 and report["total"] == 1


def test_runner_fatal_exit_has_empty_report(monkeypatch):
    """致命早退(没有 roles.json): 退出码 2, 报告为空(邮件模板变量置空)"""
    from wuxia_autoclaim import runner
    monkeypatch.setattr(runner.config, "load_roles", lambda: None)
    args = argparse.Namespace(role="", index=0, gift=0, claim_only=False,
                              no_harvest=True, no_push=True, bind_new=False,
                              channel="", quiet=True)
    assert runner.run(args) == (2, {})
