import asyncio
from types import SimpleNamespace

import pytest

from lib.custom.XKernel.mac_enforcer import MacEnforcer
from lib.custom.XKernel.mac_mcub import (
    install_mcub,
    _install_callbacks,
    _guard_methods,
    _inline_owner,
    _INLINE,
)


def make_runtime():
    class Register:
        def loop(self, interval=60, module=None):
            return lambda fn: SimpleNamespace(func=fn)

        def watcher(self, func=None, module=None):
            return func or (lambda fn: fn)

        def command(self, pattern):
            return lambda fn: fn

        def event(self, event_type, module=None):
            return lambda fn: fn

    class ModuleKernelProxy:
        def __init__(self, kernel, name):
            self._kernel = kernel
            self._module_name = name

        async def install_from_url(self, url):
            return True

        def lookup_module(self, name):
            return name

    class DatabaseProxy:
        async def set(self, key, value):
            self.value = value

        async def get(self, key):
            return self.value

    class ConfigProxy(dict):
        pass

    proxy = SimpleNamespace(
        ModuleKernelProxy=ModuleKernelProxy,
        DatabaseProxy=DatabaseProxy,
        ConfigProxy=ConfigProxy,
        get_module_db=lambda *a: DatabaseProxy(),
        get_module_config=lambda *a: ConfigProxy(),
    )
    mac = MacEnforcer(enabled=True, mode="enforcing")
    kernel = SimpleNamespace(
        _xpatch_mcmac_enforcer=mac,
        register=Register(),
        current_loading_module="Demo",
        should_deliver_module_event=lambda event, **kwargs: (
            not getattr(event, "blocked", False)
        ),
    )
    install_mcub(kernel, proxy, mac)
    return kernel, proxy, mac


@pytest.mark.parametrize(
    "action,category,allowed",
    [
        ("command", "command", True),
        ("bot_command", "command", True),
        ("watcher", "watcher", False),
        ("event:newmessage", "event", False),
        ("inline_temp", "inline_query", False),
        ("inline", "inline_query", False),
        ("callback", "callback", False),
        ("callback_handler", "callback", False),
    ],
)
def test_native_gate_and_delivery_modes(action, category, allowed):
    kernel, _, mac = make_runtime()
    mac.context.set_type("Demo", "untrusted")

    def deliver(**fields):
        return kernel.should_deliver_module_event(
            SimpleNamespace(**fields), module="Demo", action=action
        )

    assert not deliver(blocked=True) and not mac.audit
    assert deliver(is_private=True) is allowed
    assert mac.audit[-1].obj_class == category
    mac.configure(mode="permissive")
    assert deliver()
    assert mac.audit[-1].permissive is not allowed
    mac.configure(enabled=False)
    assert not deliver(blocked=True)


def test_register_and_loop_recheck():
    kernel, _, mac = make_runtime()

    async def tick():
        return 123

    loop = kernel.register.loop()(tick)
    assert asyncio.run(loop.func()) == 123
    mac.context.set_type("Demo", "untrusted")
    assert asyncio.run(loop.func()) is None
    assert mac.audit[-1].obj_class == "loop"
    assert not kernel.should_deliver_module_event(
        SimpleNamespace(is_query=True), module="Demo", action="command"
    )
    with pytest.raises(RuntimeError):
        kernel.register.watcher(tick)
    assert kernel.register.command("hello")(tick) is tick
    mac.context.set_type("Demo", "standard")
    with pytest.raises(RuntimeError):
        kernel.register.event("Raw")
    assert asyncio.run(loop.func()) == 123


def test_storage_and_lookup():
    kernel, proxy, mac = make_runtime()
    k = proxy.ModuleKernelProxy(kernel, "Demo")
    db = proxy.get_module_db(k, "Demo", False)
    config = proxy.get_module_config(kernel, "Demo", False)
    with pytest.raises(RuntimeError):
        asyncio.run(k.install_from_url("private-url"))
    asyncio.run(db.set("private-key", "private-value"))
    config["private-key"] = 1
    mac.context.set_type("Demo", "untrusted")
    assert asyncio.run(db.get("private-key")) == "private-value"
    assert config["private-key"] == 1
    with pytest.raises(RuntimeError):
        config.clear()
    with pytest.raises(RuntimeError):
        asyncio.run(db.set("private-key", None))
    with pytest.raises(RuntimeError):
        k.lookup_module("Other")
    assert "private-" not in repr(mac.audit)


def test_inline_message_operations(monkeypatch):
    import sys

    class Message:
        async def edit(self, text):
            return text

    class Base:
        def _make_class_callback_wrapper(self, func, ttl):
            return func

    monkeypatch.setitem(
        sys.modules, "core.lib.types", SimpleNamespace(InlineMessage=Message)
    )
    _install_callbacks(Base)
    _guard_methods(Message, _INLINE, _inline_owner)
    base = Base()
    base.kernel, _, mac = make_runtime()
    base.name = "Demo"

    async def handler(message):
        return await message.edit("private")

    cb = base._make_class_callback_wrapper(handler, 10)
    assert asyncio.run(cb(Message())) == "private"
    mac.context.set_type("Demo", "quarantine")
    with pytest.raises(RuntimeError):
        asyncio.run(cb(Message()))
    assert mac.audit[-1].action == "update"
    assert "private" not in repr(mac.audit)
