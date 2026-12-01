"""Keep database passwords out of error text.

redact(url): the connection string with the password replaced by ***.
safe_create_engine(url, **kw): create_engine, but a bad URL or a failed connect raises
DatabaseConnectError carrying only the error type, never the original message (which can echo the URL).
"""
import re

from sqlalchemy import create_engine, event


class DatabaseConnectError(RuntimeError):
    pass


_USERINFO = re.compile(r"(://[^:/?#\s@]*:)[^\s]*@")
_PARAM = re.compile(r"(?i)((?:password|passwd|pwd)=)[^&\s']+")


def redact(url):
    text = url.render_as_string(hide_password=True) if hasattr(url, "render_as_string") else str(url)
    return _PARAM.sub(r"\1***", _USERINFO.sub(r"\1***@", text))


def _mask_connect_errors(engine):
    @event.listens_for(engine, "handle_error")
    def _(context):
        if context.connection is None:  # failed while connecting, before any SQL ran
            err = DatabaseConnectError("连不上库：" + type(context.original_exception).__name__)
            err.__cause__ = None
            err.__suppress_context__ = True
            return err

    return engine


def safe_create_engine(url, **kwargs):
    try:
        engine = create_engine(url, **kwargs)
    except Exception as exc:
        raise DatabaseConnectError("连接串格式不对：" + type(exc).__name__) from None
    return _mask_connect_errors(engine)
