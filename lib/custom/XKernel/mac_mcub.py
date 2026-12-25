"""MCUB integration. Keep native access checks and the original handler identities."""

from __future__ import annotations

import inspect
import sys
from functools import wraps
from typing import Any

from .mac_enforcer import MacEnforcer


_DELIVERY = {
    "command": ("command", "execute"),
    "guest_command": ("guest_command", "execute"),
    "bot_command": ("command", "execute"),
    "watcher": ("watcher", "receive"),
    "event": ("event", "receive"),
    "inline": ("inline_query", "receive"),
    "inline_temp": ("inline_query", "receive"),
    "callback": ("callback", "execute"),
    "callback_handler": ("callback", "execute"),
}


_EVENT_NAMES = {
    key: "event." + name
    for name, keys in {
        "new_message": ("newmessage", "message"),
        "message_edited": ("messageedited", "edited"),
        "message_deleted": ("messagedeleted", "deleted"),
        "message_read": ("messageread", "read"),
        "chat_action": ("chataction", "action"),
        "user_update": ("userupdate", "user"),
        "inline_query": ("inlinequery", "inline"),
        "callback_query": ("callbackquery", "callback"),
        "join_request": ("joinrequest", "request"),
        "album": ("album",),
        "raw": ("raw", "custom"),
    }.items()
    for key in keys
}


def _install_delivery(kernel, mac):
    original = getattr(kernel, "should_deliver_module_event", None)
    if not callable(original):
        return

    @wraps(original)
    def deliver(event, *, module=None, action="event"):
        if not original(event, module=module, action=action):
            return False
        if not module or not mac.enabled:
            return True
        kind, _, subtype = action.partition(":")
        if kind not in _DELIVERY:
            return True
        if kind == "command" and getattr(event, "is_query", False):
            kind = "guest_command"
        cls, op = _DELIVERY[kind]
        name = kind
        if kind == "event":
            name = _EVENT_NAMES.get(subtype.lower(), "event.other")
        elif kind == "watcher":
            scope = next(
                (
                    tag
                    for tag in ("private", "group", "channel")
                    if getattr(event, "is_" + tag, False)
                ),
                "other",
            )
            name = "watcher." + scope
        return mac.check_access(module, cls, op, name, delivery=True)

    kernel.should_deliver_module_event = deliver


def _register_hook(kernel, mac, original, name):
    signature = inspect.signature(original)
    cls = {
        "bot_command": "command",
        "inline_temp": "inline_query",
        "register_callback_handler": "callback",
        "register_inline_handler": "inline_query",
    }.get(name, name)

    @wraps(original)
    def register(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        # Register uses its caller's frame for legacy decorators. Pass the actual
        # module explicitly so the extra wrapper is never recorded as owner.
        if "module" in signature.parameters and bound.arguments.get("module") is None:
            bound.arguments["module"] = inspect.getmodule(sys._getframe(1))
        owner = getattr(kernel, "current_loading_module", None) or getattr(
            bound.arguments.get("module"), "__name__", None
        )
        handler = bound.arguments.get("handler") or bound.arguments.get("func")
        if not owner:
            owner = getattr(
                getattr(handler, "__self__", None), "name", None
            ) or getattr(handler, "__module__", "unknown")
        target = (
            _EVENT_NAMES.get(bound.arguments["event_type"].lower(), "event.other")
            if name == "event"
            else name
        )
        mac.check_access(owner, cls, "register", target)
        result = original(*bound.args, **bound.kwargs)
        if name != "loop":
            return result

        @wraps(result)
        def decorate(func):
            loop = result(func)
            tick = loop.func

            @wraps(tick)
            async def checked_tick(*args, **kwargs):
                if mac.check_access(
                    owner, "loop", "execute", "loop.tick", delivery=True
                ):
                    return await tick(*args, **kwargs)

            loop.func = checked_tick
            return loop

        return decorate

    return register


_DB = {"read": ("get", "keys", "contains"), "write": ("set",), "delete": ("delete",)}
_CONFIG = {
    "read": (
        "get",
        "__getitem__",
        "__contains__",
        "__iter__",
        "keys",
        "values",
        "items",
        "__len__",
    ),
    "write": ("__setitem__", "__setattr__", "update", "setdefault", "__ior__"),
    "delete": ("clear", "pop", "popitem", "__delitem__"),
}
_KERNEL = {
    "module_lookup": {
        "read": ("lookup_module", "get_loaded_module", "iter_loaded_module_names")
    },
    "module_load": {"create": ("install_from_url",)},
    "config_db": {
        "read": (
            "get_module_config",
            "get_module_config_key",
            "get_live_module_config",
        ),
        "write": (
            "save_module_config",
            "set_module_config_key",
            "set_live_module_config",
            "update_module_config",
        ),
        "delete": ("delete_module_config", "delete_module_config_key"),
    },
    "callback": {"register": ("store_inline_callback",)},
    "inline": {"create": ("inline_form", "rich_form")},
}
_INLINE = {
    "inline": {"update": ("edit", "edit_rich"), "delete": ("delete",)},
    "callback": {"execute": ("answer",)},
}


def _operations(groups):
    return {
        method: (cls, action)
        for cls, actions in groups.items()
        for action, methods in actions.items()
        for method in methods
    }


def _checked_method(original, check):
    if inspect.iscoroutinefunction(original):

        @wraps(original)
        async def checked(*args, **kwargs):
            check(*args, **kwargs)
            return await original(*args, **kwargs)
    else:

        @wraps(original)
        def checked(*args, **kwargs):
            check(*args, **kwargs)
            return original(*args, **kwargs)

    return checked


def _method_check(resolve, name, category, action):
    def check(instance, *args, **kwargs):
        mac, owner = resolve(instance)
        if mac and owner:
            mac.check_access(owner, category, action, name)

    return check


def _guard_methods(cls, operations, resolve):
    if cls is None:
        return
    for name, (category, action) in _operations(operations).items():
        original = getattr(cls, name, None)
        if not callable(original) or getattr(original, "__mcmac_guard__", False):
            continue

        guarded = _checked_method(
            original, _method_check(resolve, name, category, action)
        )
        guarded.__mcmac_guard__ = True
        setattr(cls, name, guarded)


def _storage_factory(kernel, mac, factory, proxy):
    @wraps(factory)
    def scoped(k, module_name, is_system):
        raw = _raw_kernel(k)
        if raw is not kernel:
            return factory(k, module_name, is_system)
        system = is_system and not mac.context.has_type(module_name)
        result = factory(k, module_name, system)
        if not system and isinstance(result, storage_types):
            object.__setattr__(result, "_mcmac_owner", (mac, module_name))
        return result

    storage_types = tuple(
        t
        for t in (
            getattr(proxy, "DatabaseProxy", None),
            getattr(proxy, "ConfigProxy", None),
        )
        if isinstance(t, type)
    )
    scoped.__xpatch_mcmac_original__ = factory
    return scoped


def _raw_kernel(k):
    try:
        return object.__getattribute__(k, "_kernel")
    except AttributeError:
        return k


def _storage_owner(proxy):
    try:
        return object.__getattribute__(proxy, "_mcmac_owner")
    except AttributeError:
        return None, None


def _proxy_owner(proxy):
    kernel = object.__getattribute__(proxy, "_kernel")
    return getattr(kernel, "_xpatch_mcmac_enforcer", None), object.__getattribute__(
        proxy, "_module_name"
    )


def _inline_owner(message):
    return vars(message).get("_mcmac_owner", (None, None))


def _install_forms(base, message_type):
    original = getattr(base, "inline", None)
    if not original or getattr(original, "__mcmac_guard__", False):
        return

    @wraps(original)
    async def inline(instance, *args, **kwargs):
        result = await original(instance, *args, **kwargs)
        if (
            isinstance(result, tuple)
            and len(result) == 2
            and isinstance(result[1], message_type)
        ):
            mac = getattr(_raw_kernel(instance.kernel), "_xpatch_mcmac_enforcer", None)
            if mac:
                result[1]._mcmac_owner = (mac, instance.name)
        return result

    inline.__mcmac_guard__ = True
    base.inline = inline


def _install_callbacks(base):
    original = getattr(base, "_make_class_callback_wrapper", None)
    if not original or getattr(original, "__mcmac_guard__", False):
        return

    @wraps(original)
    def make(instance, func, ttl):
        handler = original(instance, func, ttl)
        mac = getattr(_raw_kernel(instance.kernel), "_xpatch_mcmac_enforcer", None)
        if not mac:
            return handler
        owner = instance.name

        @wraps(handler)
        async def callback(event, *args, **kwargs):
            from core.lib.types import InlineMessage

            if isinstance(event, InlineMessage):
                event._mcmac_owner = (mac, owner)
            return await handler(event, *args, **kwargs)

        return callback

    make.__mcmac_guard__ = True
    base._make_class_callback_wrapper = make


def _install_kernel_access(proxy, config_type):
    if proxy is None or getattr(proxy.__getattribute__, "__mcmac_guard__", False):
        return
    original = proxy.__getattribute__
    operations = _operations(_KERNEL)

    @wraps(original)
    def access(instance, name):
        attr = original(instance, name)
        if name == "config" and config_type is not None:
            mac, owner = _proxy_owner(instance)
            if mac and mac.enabled:
                cached = object.__getattribute__(instance, "__dict__").get(
                    "_config_proxy"
                )
                if cached is None:
                    cached = config_type(attr, owner)
                    object.__setattr__(instance, "_config_proxy", cached)
                object.__setattr__(cached, "_mcmac_owner", (mac, owner))
                return cached
        if name not in operations or not callable(attr):
            return attr
        mac, owner = _proxy_owner(instance)
        if not mac:
            return attr
        cls, action = operations[name]
        return _checked_method(
            attr, lambda *a, **kw: mac.check_access(owner, cls, action, name)
        )

    access.__mcmac_guard__ = True
    proxy.__getattribute__ = access


def install_mcub(kernel: Any, proxy: Any, mac: MacEnforcer) -> None:
    mac.system_modules = getattr(kernel, "system_modules", {})
    _install_delivery(kernel, mac)
    register = getattr(kernel, "register", None)
    for name in (
        "command",
        "guest_command",
        "bot_command",
        "event",
        "watcher",
        "loop",
        "inline_temp",
    ):
        original = getattr(register, name, None)
        if callable(original):
            setattr(register, name, _register_hook(kernel, mac, original, name))
    for name in ("register_inline_handler", "register_callback_handler"):
        original = getattr(kernel, name, None)
        if callable(original):
            setattr(kernel, name, _register_hook(kernel, mac, original, name))
    _install_kernel_access(
        getattr(proxy, "ModuleKernelProxy", None), getattr(proxy, "ConfigProxy", None)
    )
    for name in ("get_module_db", "get_module_config"):
        original = getattr(proxy, name, None)
        if callable(original):
            setattr(proxy, name, _storage_factory(kernel, mac, original, proxy))
    _guard_methods(
        getattr(proxy, "DatabaseProxy", None), {"module_db": _DB}, _storage_owner
    )
    _guard_methods(
        getattr(proxy, "ConfigProxy", None), {"config_db": _CONFIG}, _storage_owner
    )
    try:
        from core.lib.loader.base import ModuleBase
        from core.lib.types import InlineMessage
    except ImportError:
        return
    _install_forms(ModuleBase, InlineMessage)
    _install_callbacks(ModuleBase)
    _guard_methods(InlineMessage, _INLINE, _inline_owner)
