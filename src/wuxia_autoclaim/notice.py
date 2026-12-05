# -*- coding: utf-8 -*-
"""失败邮件兜底: 按返回码分级的独立通知通道(Server酱之外)

设计动机: Server酱的 SendKey 存在 config.yaml 里, 而"配置坏了"恰恰是最需要通知人的
场景 —— 所以邮件通道只认环境变量、不读 config.yaml。没设 NOTIC_EMAIL_KEY 就完全无感;
设了也只在失败时发信(成功的好消息由 Server酱负责, 这里不重复打扰)。

返回码约定(与 cli/runner 的退出码一致, 见 RET_CODE):
    0 = NORMAL          成功/无事可做, 不通知
    1 = FAILED_SIGN     业务失败(有角色许愿/领取没成)
    2 = FAILED_CONFIG   致命(roles.json 缺失/损坏、没有角色等)
    其他                未预期的返回码, 兜底也通知 + 记日志

环境变量(全部可选):
    NOTIC_EMAIL_KEY   发件配置, 三种写法(推荐第一种):
        123456@qq.com:授权码                    # SMTP 服务器按邮箱域名推导(端口 465 SSL)
        123456@qq.com:授权码@smtp.qq.com:465    # 全量指定 服务器:端口
        user:密码@smtp.corp.cn:25               # 发件账号不是邮箱时
    NOTIC_EMAIL_TO    收件地址(缺省=发件人自己, 逗号分隔可多个)

注: "授权码"是邮箱设置里开启 SMTP 服务时生成的, 不是登录密码。
"""
import functools
import os
import smtplib
from datetime import datetime
from email.message import EmailMessage
from enum import IntEnum

from wuxia_autoclaim import config
from wuxia_autoclaim.log import log

SMTP_TIMEOUT = 15       # 与 claim.push_serverchan 同档
SMTP_SSL_PORT = 465     # 465=隐式 SSL; 其他端口走 STARTTLS(服务器支持时)


class RET_CODE(IntEnum):
    """cli 退出码的语义化(IntEnum 可直接与 runner 返回的裸 int 比较)"""
    NORMAL = 0
    FAILED_SIGN = 1
    FAILED_CONFIG = 2


_HUMAN = {
    RET_CODE.NORMAL: "全部成功/无事可做",
    RET_CODE.FAILED_SIGN: "有角色许愿/领取失败(登录态失效/接口异常/被服务端拒绝等)",
    RET_CODE.FAILED_CONFIG: "配置或数据出问题(roles.json 缺失/损坏/没有角色等)",
}


def _parse_email_key(key):
    """NOTIC_EMAIL_KEY -> (user, passwd, host, port); 坏格式返回 None(log 说明原因)"""
    n_at = key.count("@")
    if n_at == 0:
        log("[notice] NOTIC_EMAIL_KEY 要含邮箱, 形如 123456@qq.com:授权码")
        return None
    if n_at >= 2:                                    # 邮箱:授权码@服务器[:端口]
        at = key.rfind("@")
        user, _, passwd = key[:at].partition(":")
        host_part = key[at + 1:]
    else:
        at, colon = key.find("@"), key.find(":")
        if 0 <= colon < at:                          # user:密码@服务器[:端口]
            user, _, passwd = key[:at].partition(":")
            host_part = key[at + 1:]
        else:                                        # 邮箱:授权码(服务器按域名推导)
            user, _, passwd = key.partition(":")
            host_part = "smtp." + user.partition("@")[2]
    if not user or not passwd:
        log("[notice] NOTIC_EMAIL_KEY 解析不出账号/授权码(形如 123456@qq.com:授权码)")
        return None
    host, _, port_s = host_part.partition(":")
    if not host:
        log("[notice] NOTIC_EMAIL_KEY 解析不出服务器"
            "(全量写法形如 123456@qq.com:授权码@smtp.qq.com:465)")
        return None
    return user, passwd, host, int(port_s) if port_s.isdigit() else SMTP_SSL_PORT


def _send_email(subject, body):
    """按 NOTIC_EMAIL_* 环境变量发信; 未配置返回 False, 任何失败只 log 不抛
    (通知是兜底, 永远不弄崩主流程)"""
    key = os.environ.get("NOTIC_EMAIL_KEY", "").strip()
    if not key:
        return False
    parsed = _parse_email_key(key)
    if parsed is None:
        return False
    user, passwd, host, port = parsed
    to = os.environ.get("NOTIC_EMAIL_TO", "").strip() or user
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = to
    msg.set_content(body)
    try:
        if port == SMTP_SSL_PORT:
            smtp = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT)
        else:
            smtp = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
        with smtp as s:
            if port != SMTP_SSL_PORT:
                s.ehlo()
                if s.has_extn("starttls"):
                    s.starttls()
                    s.ehlo()
            s.login(user, passwd)
            s.send_message(msg)
    except Exception as e:
        log("[notice] 邮件发送失败(%s:%d): %s" % (host, port, e))
        return False
    log("[notice] 已发邮件通知: %s -> %s" % (user, to))
    return True


def _render(code, command):
    """生成 (标题, 正文); command 进标题便于一眼认出是哪条命令挂了"""
    why = _HUMAN.get(code, "未预期的返回码, 请检查日志")
    subject = "[wuxia-autoclaim] %s 未成功(返回码 %d)" % (command, code)
    body = "\n".join([
        "命令: %s" % command,
        "返回码: %d" % code,
        "含义: %s" % why,
        "时间: %s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "",
        "排查:",
        "  1. wuxia-autoclaim status   # 看角色/凭据/通道状态",
        "  2. 日志: %s" % config.log_file(),
    ])
    return subject, body


def notic(ret_code, **kw_args):
    """命令收尾: 失败则发邮件通知, 返回原返回码(不吞退出码)。

    kw_args:
        command  命令名(进邮件标题, 缺省 "run")
    成功(0)不通知, 好消息由 Server酱推送; 未配 NOTIC_EMAIL_KEY 时完全无感。
    """
    try:
        code = int(ret_code)
    except (TypeError, ValueError):
        code = RET_CODE.FAILED_CONFIG.value
    if code == RET_CODE.NORMAL.value:
        return code
    subject, body = _render(code, kw_args.get("command") or "run")
    _send_email(subject, body)        # 成败只影响日志, 不影响返回码
    return code


def wrapper_notice(func):
    """装饰器: 命令函数结束后按其返回码自动 notic()(cli 里 run/harvest 在用)。

    返回码原样透传; SystemExit(如 select_roles 没匹配到角色)也先通知再原样重抛;
    其余异常不打扰 —— 崩溃应该带着堆栈直接暴露, 不用邮件掩盖。
    """
    command = func.__name__.removeprefix("cmd_")

    @functools.wraps(func)
    def _wrap(*args, **kwargs):
        try:
            code = func(*args, **kwargs)
        except SystemExit as e:
            notic(0 if e.code is None else (e.code if isinstance(e.code, int)
                                            else RET_CODE.FAILED_CONFIG.value),
                  command=command)
            raise
        notic(code, command=command)
        return code
    return _wrap
