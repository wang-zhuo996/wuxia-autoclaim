# -*- coding: utf-8 -*-
"""失败邮件兜底: 按返回码分级的独立通知通道(Server酱之外)

设计动机: Server酱的 SendKey 存在 config.yaml 里, 而"配置坏了"恰恰是最需要通知人的
场景 —— 所以邮件通道只认环境变量、不读 config.yaml。没设 NOTIC_EMAIL_KEY 就完全无感;
设了也只在失败时发信(成功的好消息由 Server酱负责, 这里不重复打扰)。

返回码约定(与 cli/runner 的退出码一致, 见 RET_CODE):
    0 = NORMAL          成功/无事可做, 不通知
    1 = FAILED_SIGN     业务失败(有角色许愿/领取没成)
    2 = FAILED_CONFIG   致命(roles.json 缺失/损坏、没有角色、未捕获崩溃等)
    其他                未预期的返回码, 兜底也通知 + 记日志

邮件标题与正文来自模板: <数据目录>/notice-template.html(HTML 模板, 邮件按 text/html 渲染;
不存在用内置默认, 示例见 data/notice-template.example.html, 变量清单见 README「失败邮件模板」)。
模板规则: HTML 注释不进邮件; {?变量} 条件块随值有无取舍(空段落整段隐藏);
变量值替换前做 HTML 转义(标题是纯文本头, 不转义)。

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
import re
import smtplib
import traceback
from datetime import datetime
from email.message import EmailMessage
from enum import IntEnum
from html import escape as html_escape

from wuxia_autoclaim import config
from wuxia_autoclaim.log import log

SMTP_TIMEOUT = 15       # 与 claim.push_serverchan 同档
SMTP_SSL_PORT = 465     # 465=隐式 SSL; 其他端口走 STARTTLS(服务器支持时)
LOG_TAIL_LINES = 50     # 邮件附带的日志行数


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
    msg.set_content(body, subtype="html")     # 正文即 HTML(变量值已在渲染时转义)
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


# ---------------------------------------------------------------- 邮件模板

# 内置默认模板(HTML): 邮件客户端普遍不认 <style> 标签, 所以样式全部内联在元素上。
# {?变量} 条件块让没有内容的段落整段隐藏(如 harvest 失败没有角色明细、非崩溃没有堆栈);
# 多行的变量(失败明细/堆栈/日志尾)放 <pre> 里换行才可见。
DEFAULT_TEMPLATE = """\
Subject: [wuxia-autoclaim] {command} 未成功(返回码 {code})
<!DOCTYPE html>
<html lang="zh-CN">
<body style="margin:0;padding:24px 12px;background:#f2f3f5;color:#1f2329;font-family:'PingFang SC','Hiragino Sans GB','Microsoft YaHei','Segoe UI',Helvetica,Arial,sans-serif;">
<div style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e3e5e8;border-radius:8px;overflow:hidden;">
<div style="padding:14px 24px;background:#d93025;color:#ffffff;">
<span style="font-size:18px;font-weight:bold;">wuxia-autoclaim</span>
<span style="font-size:13px;opacity:.85;margin-left:10px;">运行失败通知</span>
</div>
<div style="padding:20px 24px;font-size:14px;line-height:1.7;">
<p style="margin:0 0 16px;">{why}</p>
<table style="width:100%;border-collapse:collapse;font-size:13px;margin:0 0 8px;">
<tr><td style="padding:4px 12px 4px 0;color:#6b7280;white-space:nowrap;">时间</td><td style="padding:4px 0;">{time}</td></tr>
<tr><td style="padding:4px 12px 4px 0;color:#6b7280;white-space:nowrap;">命令</td><td style="padding:4px 0;">{command}(返回码 {code})</td></tr>
{?total}<tr><td style="padding:4px 12px 4px 0;color:#6b7280;white-space:nowrap;">角色</td><td style="padding:4px 0;">成功 {ok_count} / 参与 {total}</td></tr>{/total}
</table>
{?failed_roles}<p style="margin:16px 0 6px;font-size:12px;color:#6b7280;letter-spacing:1px;">失败角色明细</p>
<pre style="margin:0;padding:12px 14px;background:#f8f9fb;border:1px solid #e3e5e8;border-radius:6px;font-size:12px;line-height:1.6;white-space:pre-wrap;word-break:break-all;">{failed_roles}</pre>
{/failed_roles}{?error_stack}<p style="margin:16px 0 6px;font-size:12px;color:#6b7280;letter-spacing:1px;">异常堆栈</p>
<pre style="margin:0;padding:12px 14px;background:#fff5f5;border:1px solid #f5c6c6;border-radius:6px;font-size:12px;line-height:1.6;white-space:pre-wrap;word-break:break-all;">{error_stack}</pre>
{/error_stack}<p style="margin:16px 0 6px;font-size:12px;color:#6b7280;letter-spacing:1px;">最近日志(末 {log_tail_lines} 行)</p>
<pre style="margin:0;padding:12px 14px;background:#f8f9fb;border:1px solid #e3e5e8;border-radius:6px;font-size:12px;line-height:1.6;white-space:pre-wrap;word-break:break-all;">{log_tail}</pre>
</div>
<div style="padding:12px 24px;background:#f8f9fb;border-top:1px solid #e3e5e8;font-size:12px;color:#6b7280;line-height:1.8;word-break:break-all;">
完整日志: {log_file}<br>
排查: 先跑 wuxia-autoclaim status 看角色与通道状态
</div>
</div>
</body>
</html>
"""


def _load_template():
    """数据目录的 notice-template.html 优先; 不存在/为空/读不了回落内置默认"""
    f = config.notice_template_file()
    if not f.exists():
        return DEFAULT_TEMPLATE
    try:
        text = f.read_text("utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        log("[notice] 模板 %s 读不了(%s), 本次用内置默认" % (f, e))
        return DEFAULT_TEMPLATE
    if not text.strip():
        log("[notice] 模板 %s 是空文件, 本次用内置默认" % f)
        return DEFAULT_TEMPLATE
    return text


def _strip_comments(text):
    """去掉 <!-- --> 注释(模板里写给自己看的说明不进邮件, 用 HTML 自己的注释语法)"""
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def _render_template(text, variables, as_html=False):
    """{变量} 替换 + {?变量}...{/变量} 条件块(该变量非空才保留整块)。
    先替换后取舍: 条件块内的变量照常替换; 拼错的变量名/条件块原样保留(便于发现)。
    as_html 时先转义值再替换 —— 模板是 HTML 标记、变量值是纯文本,
    日志/堆栈里的 <>& 不会破坏页面结构(邮件标题是纯文本头, 不走这条)"""
    def fill(v):
        s = str(v)
        return html_escape(s) if as_html else s

    def sub(m):
        v = variables.get(m.group(1))
        if v is None:
            return m.group(0)                        # 不认识的变量原样保留
        if isinstance(v, (list, tuple)):
            return "\n\n".join(fill(x) for x in v)
        return fill(v)
    text = re.sub(r"\{(\w+)\}", sub, text)

    def cond(m):
        v = variables.get(m.group(1))
        if v is None:
            return m.group(0)                        # 不认识的条件块原样保留
        return "" if v == "" or v == [] or v == () else m.group(2)
    return re.sub(r"\{\?(\w+)\}(.*?)\{/\1\}", cond, text, flags=re.S)


def _log_tail():
    """日志文件末尾若干行(免开电脑就能从邮件里看到最后发生了什么)"""
    try:
        lines = config.log_file().read_text("utf-8", errors="replace").splitlines()
    except OSError:
        return "(日志不可读: %s)" % config.log_file()
    return "\n".join(lines[-LOG_TAIL_LINES:])


def _build_vars(code, kw_args):
    """组装模板变量: 基础变量(每次都在) + 命令附加(run 的角色明细/崩溃的堆栈)。

    视命令而定的变量没有提供时置空 —— 这样默认模板/用户模板里写它们, 不会在
    邮件里留下裸的花括号; 而真正拼错的变量名不在字典里, 由 _render_template 原样保留。
    """
    v = {
        "command": kw_args.pop("command", "run"),
        "code": code,
        "why": _HUMAN.get(code, "未预期的返回码, 请检查日志"),
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "log_file": str(config.log_file()),
        "log_tail": _log_tail(),
        "log_tail_lines": LOG_TAIL_LINES,
        "template_file": str(config.notice_template_file()),
        "failed_roles": "", "ok_count": "", "total": "", "error_stack": "",
    }
    v.update(kw_args)
    return v


def _render(code, kw_args):
    """模板 + 变量 -> (subject, body); 模板首行 Subject: 行可选(缺省用默认标题)。
    正文按 HTML 渲染(值转义), 标题是纯文本头(不转义)"""
    variables = _build_vars(code, kw_args)
    lines = _strip_comments(_load_template()).splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    subject = None
    if lines and lines[0].strip().lower().startswith("subject:"):
        subject = lines[0].strip()[len("subject:"):].strip()
        lines = lines[1:]
    if subject is None:
        subject = "[wuxia-autoclaim] {command} 未成功(返回码 {code})"
    body = _render_template("\n".join(lines).strip("\n"), variables, as_html=True)
    return _render_template(subject, variables), body


def notic(ret_code, **kw_args):
    """命令收尾: 失败则按模板渲染邮件发出去, 返回原返回码(不吞退出码)。

    kw_args: command=命令名(进邮件, 缺省 "run"); 其余视为附加模板变量
    (runner 传 failed_roles/ok_count/total, 崩溃时 wrapper 传 error_stack)。
    成功(0)不通知; 未配 NOTIC_EMAIL_KEY 时完全无感; 发送失败只记日志。
    """
    try:
        code = int(ret_code)
    except (TypeError, ValueError):
        code = RET_CODE.FAILED_CONFIG.value
    if code == RET_CODE.NORMAL.value:
        return code
    subject, body = _render(code, kw_args)
    _send_email(subject, body)        # 成败只影响日志, 不影响返回码
    return code


def wrapper_notice(func):
    """装饰器: 命令函数结束后按其返回码自动 notic()(cli 里 run/harvest 在用)。

    返回码原样透传; 被装饰函数也可以返回 (code, 附加模板变量dict) 两个元素,
    供邮件模板取角色明细(run 的 failed_roles/ok_count/total 走这条路)。
    SystemExit(如 select_roles 没匹配到角色)与未捕获异常都先通知再原样上抛 ——
    无人值守场景下崩溃正是最该报信的时刻, 异常邮件会带上完整堆栈(error_stack);
    上抛保证控制台行为不变, 崩溃不被邮件掩盖。
    """
    command = func.__name__.removeprefix("cmd_")

    @functools.wraps(func)
    def _wrap(*args, **kwargs):
        try:
            result = func(*args, **kwargs)
        except SystemExit as e:
            notic(0 if e.code is None else (e.code if isinstance(e.code, int)
                                            else RET_CODE.FAILED_CONFIG.value),
                  command=command)
            raise
        except Exception:
            notic(RET_CODE.FAILED_CONFIG.value, command=command,
                  error_stack=traceback.format_exc())
            raise
        extra = {}
        if isinstance(result, tuple):
            result, extra = result[0], dict(result[1])
        extra.pop("command", None)                 # 防与装饰器传入的命令名撞车
        notic(result, command=command, **extra)
        return result
    return _wrap
