"""저장소 구현의 드라이버 오류를 저장소 중립 오류(app.db.store_errors)로 바꾸는 클래스 장식자."""

import functools
import inspect
from contextlib import AbstractContextManager


def translator(driver_error, convert):
    """driver_error를 convert(error)로 바꿔 올리는 클래스 장식자를 만든다.

    공개 메서드만 감싼다. contextmanager가 돌려주는 문맥과 generator는 진입·종료·반복 중
    오류도 바꾼다.
    """

    def translated(function):
        if inspect.isgeneratorfunction(function):

            @functools.wraps(function)
            def generator(*args, **kwargs):
                try:
                    return (yield from function(*args, **kwargs))
                except driver_error as error:
                    raise convert(error) from error

            return generator

        @functools.wraps(function)
        def call(*args, **kwargs):
            try:
                result = function(*args, **kwargs)
            except driver_error as error:
                raise convert(error) from error
            if isinstance(result, AbstractContextManager):
                return _TranslatedContext(result, driver_error, convert)
            return result

        return call

    def translate_errors(cls):
        for name, member in list(vars(cls).items()):
            if not name.startswith("_") and inspect.isfunction(member):
                setattr(cls, name, translated(member))
        return cls

    return translate_errors


class _TranslatedContext:
    def __init__(self, context, driver_error, convert):
        self.context, self.driver_error, self.convert = context, driver_error, convert

    def __enter__(self):
        try:
            return self.context.__enter__()
        except self.driver_error as error:
            raise self.convert(error) from error

    def __exit__(self, kind, value, traceback):
        try:
            handled = self.context.__exit__(kind, value, traceback)
        except self.driver_error as error:
            raise self.convert(error) from error
        if not handled and isinstance(value, self.driver_error):
            raise self.convert(value) from value
        return handled
