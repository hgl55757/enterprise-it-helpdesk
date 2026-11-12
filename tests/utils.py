"""
提供辅助函数，使单元测试更易编写且不易因细节变化而失效。
"""

from __future__ import annotations

import email
import random
import re
import string
import unicodedata
from email import encoders
from email.message import Message
from email.mime.base import MIMEBase
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from io import BytesIO
from typing import Any

import factory
import faker
from numpy.random import randint
from PIL import Image


def strip_accents(text):
    """
    移除输入字符串中的重音符号，仅支持 Python 3。
    :param text: 输入字符串。
    :return: 处理后的字符串。
    """
    text = unicodedata.normalize("NFD", text)
    text = text.encode("ascii", "ignore")
    text = text.decode("utf-8")
    return str(text)


def text_to_id(text):
    """
    将输入文本转换为标识。
    :param text: 输入字符串。
    :return: 转换后的字符串。
    """
    text = strip_accents(text.lower())
    text = re.sub("[ ]+", "_", text)
    text = re.sub("[^0-9a-zA-Z_-]", "", text)
    return text


def get_random_string(length: int = 16) -> str:
    return "".join(
        [random.choice(string.ascii_letters + string.digits) for _ in range(length)]
    )


def generate_random_image(image_format, array_dims):
    """
    根据随机数组创建图片。
    :param image_format: PNG 或 JPEG。
    :param array_dims: 数组维度元组。
    :return: 图片编码后的字节串。
    """
    image_bytes = randint(low=0, high=255, size=array_dims, dtype="uint8")
    io = BytesIO()
    image_pil = Image.fromarray(image_bytes)
    image_pil.save(io, image_format, subsampling=0, quality=100)
    return io.getvalue()


def get_random_image(image_format: str = "PNG", size: int = 5):
    """
    返回随机图片。
    image_format 为 PNG 或 JPEG；返回编码后的图片内容。
    """
    return generate_random_image(image_format, (size, size, 3))


def get_fake(provider: str, locale: str = "en_US", min_length: int = 5) -> Any:
    """
    根据 provider 生成随机字符串、浮点数或整数等；支持 text、sentence、word 等，例如 get_fake('name') 返回 Buzz Aldrin。
    """
    string = factory.Faker(provider).evaluate(
        {},
        None,
        {
            "locale": locale,
        },
    )
    while len(string) < min_length:
        string += factory.Faker(provider).evaluate(
            {},
            None,
            {
                "locale": locale,
            },
        )
    return string


def get_fake_html(locale: str = "en_US", wrap_in_body_tag=True) -> Any:
    """
    根据 provider 生成随机内容，例如 text、sentence；get_fake('name') 可生成 Buzz Aldrin。
    """
    html = factory.Faker("sentence").evaluate(
        {},
        None,
        {
            "locale": locale,
        },
    )
    for _ in range(4):
        html += (
            "<li>"
            + factory.Faker("sentence").evaluate(
                {},
                None,
                {
                    "locale": locale,
                },
            )
            + "</li>"
        )
    for _ in range(4):
        html += "<p>" + factory.Faker("text").evaluate(
            {},
            None,
            {
                "locale": locale,
            },
        )
    return f"<body>{html}</body>" if wrap_in_body_tag else html


def generate_email_address(
    locale: str = "en_US",
    use_short_email: bool = False,
    real_name_format: str | None = "{last_name}, {first_name}",
    last_name_override: str | None = None,
) -> tuple[str, str, str, str]:
    """
    生成符合 RFC 2822 的邮箱地址。
    :param locale: 姓名所用语言区域。
    :param use_short_email: True 时地址中不含真实姓名，默认 False。
    :param real_name_format: 姓名格式，默认 {last_name}, {first_name}。
    :param last_name_override: 自定义姓氏，可用于测试特殊字符。
    :return: 邮件头格式地址、短邮箱、名、姓。
    """
    fake = faker.Faker(locale=locale)
    first_name = fake.first_name()
    last_name = last_name_override or fake.last_name()
    real_name = (
        None
        if use_short_email
        else real_name_format.format(first_name=first_name, last_name=last_name)
    )
    # 添加随机字符串，避免生成真实域名。
    email_address = "{}.{}@{}".format(
        first_name.replace(" ", "").encode("ascii", "ignore").lower().decode(),
        last_name.replace(" ", "").encode("ascii", "ignore").lower().decode(),
        get_random_string(5) + fake.domain_name(),
    )
    # 按 RFC 2822 格式化邮箱地址并返回。
    return (
        email.utils.formataddr((real_name, email_address)),
        email_address,
        first_name,
        last_name,
    )


def generate_file_mime_part(
    locale: str = "en_US", filename: str | None = None, content: str | None = None
) -> Message:
    """
    :param locale: 文件名和附件内容使用的语言区域。
    :param filename: 指定文件名，未提供时随机生成。
    :param content: 指定内容，未提供时生成随机字符串。
    """
    part = MIMEBase("application", "octet-stream")
    part.set_payload(
        get_fake("text", locale=locale, min_length=1024) if content is None else content
    )
    encoders.encode_base64(part)
    if not filename:
        filename = get_fake("word", locale=locale, min_length=8) + ".txt"
    part.add_header("Content-Disposition", f"attachment; filename={filename}")
    return part


def generate_executable_mime_part(
    locale: str = "en_US", filename: str | None = None, content: str | None = None
) -> Message:
    """
    :param locale: 文件名和附件内容使用的语言区域。
    :param filename: 指定文件名，未提供时随机生成。
    :param content: 指定内容，未提供时生成随机字符串。
    """
    part = MIMEBase("application", "vnd.microsoft.portable-executable")
    part.set_payload(
        get_fake("text", locale=locale, min_length=1024) if content is None else content
    )
    encoders.encode_base64(part)
    if not filename:
        filename = get_fake("word", locale=locale, min_length=8) + ".exe"
    part.add_header("Content-Disposition", f"attachment; filename={filename}")
    return part


def generate_image_mime_part(
    locale: str = "en_US",
    imagename: str | None = None,
    disposition_primary_type: str = "attachment",
) -> Message:
    """
    :param locale: 文件名与附件内容的语言区域。
    :param filename: 指定文件名，未提供时随机生成。
    """
    part = MIMEImage(generate_random_image(image_format="JPEG", array_dims=(200, 200)))
    # part.set_payload(get_fake("text", locale=locale, min_length=1024))
    encoders.encode_base64(part)
    if not imagename:
        imagename = get_fake("word", locale=locale, min_length=8) + ".jpg"
    part.add_header(
        "Content-Disposition", disposition_primary_type + f"; filename= {imagename}"
    )
    return part


def generate_email_list(
    address_cnt: int = 3, locale: str = "en_US", use_short_email: bool = False
) -> str:
    """
    生成用于 MIME 邮件头的邮箱地址列表。
    :param address_cnt: 地址数量。
    :param locale: 真实姓名及主题的语言区域。
    :param use_short_email: True 时省略真实姓名。
    """
    email_address_list = [
        generate_email_address(locale, use_short_email=use_short_email)[0]
        for _ in range(address_cnt)
    ]
    return ",".join(email_address_list)


def add_simple_email_headers(
    message: Message, locale: str = "en_US", use_short_email: bool = False
) -> tuple[tuple[str, str], tuple[str, str]]:
    """
    为 MIME 部分添加关键邮件头。
    :param message: 待添加邮件头的 MIME 部分。
    :param locale: 姓名及主题语言区域。
    :param use_short_email: True 时 To、From 仅含邮箱地址。
    """
    to_meta = generate_email_address(locale, use_short_email=use_short_email)
    from_meta = generate_email_address(locale, use_short_email=use_short_email)

    message["Subject"] = get_fake("sentence", locale=locale)
    message["From"] = from_meta[0]
    message["To"] = to_meta[0]
    return from_meta, to_meta


def generate_mime_part(
    locale: str = "en_US",
    part_type: str = "plain",
    body: str | None = None,
) -> Message | None:
    """
    生成指定类型的 MIME 部分。
    :param locale: 随机字符串语言区域。
    :param text_type: plain、html、image（附件）或 file（附件）。
    :param body: 提供时仅加入纯文本部分。
    """
    if "plain" == part_type:
        if body is None:
            body = get_fake("text", locale=locale, min_length=1024)
        msg = MIMEText(body, part_type)
    elif "html" == part_type:
        body = get_fake_html(locale=locale, wrap_in_body_tag=True)
        msg = MIMEText(body, part_type)
    elif "file" == part_type:
        msg = generate_file_mime_part(locale=locale)
    elif "executable" == part_type:
        msg = generate_executable_mime_part(locale=locale)
    elif "image" == part_type:
        msg = generate_image_mime_part(locale=locale)
    else:
        raise NotImplementedError("Mime part not implemented: " + part_type)
    return msg


def generate_multipart_email(
    locale: str = "en_US",
    type_list: list[str] | None = None,
    sub_type: str | None = None,
    use_short_email: bool = False,
    body: str | None = None,
) -> tuple[Message, tuple[str, str], tuple[str, str]]:
    """
    生成含邮件头及指定多部分内容的邮件。
    :param locale: 语言区域。
    :param type_list: plain、html、image、file、executable（.exe 附件）等。
    :param sub_type: multipart 子类型，默认 mixed。
    :param use_short_email: True 时 To、From 仅含邮箱地址。
    :param body: 提供时仅加入纯文本部分。
    """
    if type_list is None:
        type_list = ["plain", "html", "image"]
    msg = MIMEMultipart(sub_type) if sub_type else MIMEMultipart()
    for part_type in type_list:
        msg.attach(generate_mime_part(locale=locale, part_type=part_type, body=body))
    from_meta, to_meta = add_simple_email_headers(
        msg, locale=locale, use_short_email=use_short_email
    )
    return msg, from_meta, to_meta


def generate_text_email(
    locale: str = "en_US",
    use_short_email: bool = False,
    body: str | None = None,
) -> tuple[Message, tuple[str, str], tuple[str, str]]:
    """
    生成包含邮件头的邮件。
    """
    if body is None:
        body = get_fake("text", locale=locale, min_length=1024)
    msg = MIMEText(body)
    from_meta, to_meta = add_simple_email_headers(
        msg, locale=locale, use_short_email=use_short_email
    )
    return msg, from_meta, to_meta


def generate_html_email(
    locale: str = "en_US", use_short_email: bool = False
) -> tuple[Message, tuple[str, str], tuple[str, str]]:
    """
    生成包含邮件头的邮件。
    """
    body = get_fake_html(locale=locale)
    msg = MIMEText(body)
    from_meta, to_meta = add_simple_email_headers(
        msg, locale=locale, use_short_email=use_short_email
    )
    return msg, from_meta, to_meta


def generate_email_with_subject(
    subject: str,
    locale: str = "en_US",
    use_short_email: bool = False,
    body: str | None = None,
    html_body: str | None = None,
) -> tuple[Message, tuple[str, str], tuple[str, str]]:
    """
    生成指定主题、可选纯文本与 HTML 正文的邮件。
    :param subject: 邮件主题。
    :param locale: 姓名和正文使用的语言区域。
    :param use_short_email: True 时 To、From 仅含邮箱。
    :param body: 可选纯文本正文，None 时生成随机正文。
    :param html_body: 可选 HTML 正文，None 且有纯文本正文时生成随机 HTML。
    """
    from_meta = generate_email_address(locale, use_short_email=use_short_email)
    to_meta = generate_email_address(locale, use_short_email=use_short_email)

    if body is None and html_body is None:
        body = get_fake("text", locale=locale, min_length=1024)
        html_body = get_fake_html(locale=locale, wrap_in_body_tag=True)
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText(body, "plain"))
        msg.attach(MIMEText(html_body, "html"))
    elif body is not None and html_body is None:
        msg = MIMEText(body, "plain")
    elif body is None and html_body is not None:
        msg = MIMEText(html_body, "html")
    else:  # body 与 html_body 均已提供。
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText(body, "plain"))
        msg.attach(MIMEText(html_body, "html"))

    msg["Subject"] = subject
    msg["From"] = from_meta[0]
    msg["To"] = to_meta[0]
    return msg, from_meta, to_meta
