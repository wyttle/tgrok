"""读文件：群里的文件怎么告诉模型，read_file 读 PDF、Word、文本，读不了时照实说。"""

import io
import zipfile

import pypdf
import pytest
from fakes import CTX, NOW, capture_replies, group, mention, ns, run, update_of, user
from telegram import Chat, Document, Message, Update

from tgrok import config, files, handlers, tg_auth, tools
from tgrok.memory import store

CHAT = -7


def _pdf(*pages, password=None):
    """每页一行文字的最小 PDF；空串是没有文字的页。"""
    writer = pypdf.PdfWriter()
    for text in pages:
        page = writer.add_blank_page(200, 200)
        font = pypdf.generic.DictionaryObject({
            pypdf.generic.NameObject("/Type"): pypdf.generic.NameObject("/Font"),
            pypdf.generic.NameObject("/Subtype"): pypdf.generic.NameObject("/Type1"),
            pypdf.generic.NameObject("/BaseFont"): pypdf.generic.NameObject("/Helvetica")})
        page[pypdf.generic.NameObject("/Resources")] = pypdf.generic.DictionaryObject({
            pypdf.generic.NameObject("/Font"): pypdf.generic.DictionaryObject({pypdf.generic.NameObject("/F1"): font})})
        stream = pypdf.generic.DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 10 100 Td ({text}) Tj ET".encode() if text else b"")
        page[pypdf.generic.NameObject("/Contents")] = writer._add_object(stream)
    if password:
        writer.encrypt(password, algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _zip(name, body):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, body)
    return out.getvalue()


def _docx(body):
    return _zip("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                                     f"<w:body>{body}</w:body></w:document>")


def _p(text):
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def _file_msg(mid=60, name="合同.pdf", size=1000, chat=None, **kw):
    return Message(mid, NOW, chat or group(CHAT), from_user=user(6, "小李"),
                   document=Document(f"f{mid}", f"u{mid}", file_name=name, file_size=size), **kw)


def _bot(data):
    """能下载 data 的假 bot；downloads 记下载次数。"""
    downloads = []

    async def download_as_bytearray():
        return bytearray(data)

    async def get_file(file_id):
        downloads.append(file_id)
        return ns(download_as_bytearray=download_as_bytearray)

    return ns(get_file=get_file, downloads=downloads)


def _read(data, *args, **msg):
    m = _file_msg(**msg)
    bot = _bot(data)
    files.register(bot, m)
    calls = [{"file_id": m.message_id, **a} for a in args] or [{"file_id": m.message_id}]
    return run(tools.REGISTRY["read_file"].run_batch(calls, m.chat_id)), bot


def test_a_file_in_the_group_can_be_read_when_someone_asks_about_it(monkeypatch):
    captured = capture_replies(monkeypatch)
    tg_auth.allowed_users.add(5)
    config.MEMORY_OBSERVE_CHATS = {CHAT}
    sent = _file_msg()
    assert handlers.MESSAGE_FILTER.check_update(Update(1, message=sent))
    run(handlers.handle_message(update_of(sent), CTX))
    assert [m.text for m in store.search_messages(CHAT)] == ["[文件：合同.pdf]"]

    run(handlers.handle_message(update_of(mention(61, group(CHAT), user(5, "阿强"), "刚才的文件说了啥")), CTX))
    assert "[文件 #60：合同.pdf]" in captured[-1][-1]["content"] and files.readable(CHAT, 60)

    files.clear()  # 重启过：引用那条文件提问还能读
    ask = Message(62, NOW, group(CHAT), from_user=user(5, "阿强"), text="@bot 总结", reply_to_message=sent,
                  entities=mention(1, group(CHAT), user(5, "阿强"), "").entities)
    run(handlers.handle_message(update_of(ask), CTX))
    assert "「合同.pdf」，file_id=60" in captured[-1][-1]["content"] and files.readable(CHAT, 60)
    assert files.readable(-999, 60) is None  # 别的聊天拿不到


def test_a_bare_file_in_private_chat_gets_an_answer(monkeypatch):
    captured = capture_replies(monkeypatch)
    tg_auth.allowed_users.add(6)
    run(handlers.handle_message(update_of(_file_msg(chat=Chat(6, "private"))), CTX))
    assert "file_id=60" in captured[-1][-1]["content"]


def test_pdf_and_word_text_is_extracted():
    [pdf], _ = _read(_pdf("Rent is 900 EUR", "", "Signed in Lisbon"))
    assert pdf.ok and "[第 1 页]\nRent is 900 EUR" in pdf.content and "[第 3 页]\nSigned in Lisbon" in pdf.content
    table = f"<w:tbl><w:tr><w:tc>{_p('房租')}</w:tc><w:tc>{_p('900')}</w:tc></w:tr></w:tbl>"
    [word], _ = _read(_docx(_p("租房合同") + table + _p("签字")), mid=70, name="合同.docx")
    assert word.ok and word.content.endswith("租房合同\n房租 | 900\n签字")


@pytest.mark.parametrize("data", ["代码 = 1".encode(), "代码 = 1".encode("gb18030"), "代码 = 1".encode("utf-16"),
                                  "\ufeff代码 = 1".encode()])
def test_text_files_in_common_encodings(data):
    [out], _ = _read(data, name="a.py")
    assert out.ok and out.content.endswith("\n\n代码 = 1")


def test_long_files_are_read_in_parts_from_one_download():
    text = "".join(f"{i:05d}" for i in range(9000))
    outs, bot = _read(text.encode(), {}, {"start": 20000}, {"start": 40000}, {"start": 99999}, {"start": 1})
    body = [o.content.split("\n\n")[1] for o in outs[:3]]
    assert "".join(body) == text and len(bot.downloads) == 1
    assert "start=20000" in outs[0].content and "接着读" not in outs[2].content
    assert not outs[3].ok and "45000" in outs[3].content
    assert not outs[4].ok and "最多读 4 段" in outs[4].content


@pytest.mark.parametrize("data, reason", [
    (_pdf("secret", password="pw"), "有密码"),
    (_pdf("", ""), "扫描件"),
    (b"%PDF-1.7 broken", "没读成"),
    (_zip("xl/workbook.xml", "<x/>"), "格式读不了"),
    (b"PK\x03\x04 broken", "没读成"),
    (b"\x7fELF\x00\x00\x01", "格式读不了"),
    (b"  \n", "空的"),
])
def test_unreadable_files_say_why(data, reason):
    [out], _ = _read(data)
    assert not out.ok and reason in out.content


def test_oversized_file_is_not_downloaded():
    [out], bot = _read(b"x", size=30 * 1024 * 1024)
    assert not out.ok and "20MB" in out.content and not bot.downloads
    assert "20MB" in files.note(files.file_entry(_file_msg(size=30 * 1024 * 1024)))


def test_a_file_that_hangs_the_parser_is_killed(monkeypatch):
    monkeypatch.setattr(files, "PARSE_TIMEOUT", 0.01)
    [out], _ = _read(_pdf("x"))
    assert not out.ok and "没读成" in out.content
