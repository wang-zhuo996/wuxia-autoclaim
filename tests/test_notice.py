# -*- coding: utf-8 -*-
"""notice 单测: 返回码分级/邮件配置解析/SMTP 替身收发/装饰器透传(全程不触网)"""
import pytest

from wuxia_autoclaim import config, notice


class _FakeSMTP:
    """SMTP 替身: 记录 host/port/登录/发信, 供断言用什么配置发给了谁"""
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.calls = host, port, []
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
