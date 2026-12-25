from __future__ import annotations

import sys
from typing import Any

from .mac_enforcer import AuditMode, EnforceMode, MacEnforcer
from .mac_types import Action, ObjectClass
from .mac_mcub import install_mcub

_TG_METHOD_CLASS = {
    "send_message": ObjectClass.TG_SEND.value,
    "send_file": ObjectClass.TG_SEND.value,
    "edit_message": ObjectClass.TG_SEND.value,
    "delete_messages": ObjectClass.TG_DELETE.value,
    "kick_participant": ObjectClass.TG_ADMIN.value,
    "ban_participant": ObjectClass.TG_ADMIN.value,
    "edit_permissions": ObjectClass.TG_ADMIN.value,
    "edit_admin": ObjectClass.TG_ADMIN.value,
    "edit_profile": ObjectClass.TG_ACCOUNT.value,
    "pin_message": ObjectClass.TG_ADMIN.value,
    "unpin_message": ObjectClass.TG_ADMIN.value,
    "delete_dialog": ObjectClass.TG_DELETE.value,
    "download_media": ObjectClass.NETWORK.value,
    "download_file": ObjectClass.NETWORK.value,
}

# Only intercept known event operations. Other attributes (including text,
# regex matches and helper methods) retain their original semantics.
_EVENT_METHODS = {
    ObjectClass.TG_SEND: (
        "reply",
        "respond",
        "edit",
        "forward_to",
        "react",
        "send",
        "send_file",
    ),
    ObjectClass.TG_DELETE: ("delete",),
    ObjectClass.TG_ADMIN: (
        "pin",
        "unpin",
        "kick",
        "ban",
        "unban",
        "restrict",
        "promote",
    ),
    ObjectClass.INLINE: ("answer", "click"),
    ObjectClass.NETWORK: (
        "download_media",
        "get_reply_message",
        "get_message",
        "get_sender",
        "get_chat",
        "get_input_sender",
        "get_input_chat",
        "get_buttons",
        "reload",
        "mark_read",
    ),
}
_EVENT_METHOD_CLASS = {
    name: cls.value for cls, methods in _EVENT_METHODS.items() for name in methods
}


def ensure_enforcer(kernel: Any) -> MacEnforcer:
    enforcer = getattr(kernel, "_xpatch_mcmac_enforcer", None)
    if enforcer is None:
        enforcer = MacEnforcer(
            enabled=bool(getattr(kernel, "_xpatch_mcmac_enabled", False)),
            mode=str(
                getattr(kernel, "_xpatch_mcmac_mode", EnforceMode.PERMISSIVE.value)
            ),
            audit_mode=str(
                getattr(kernel, "_xpatch_mcmac_audit_mode", AuditMode.ALL.value)
            ),
            logger=getattr(kernel, "logger", None),
        )
        setattr(kernel, "_xpatch_mcmac_enforcer", enforcer)
    else:
        enforcer.logger = getattr(kernel, "logger", None)
    return enforcer


def configure(
    kernel: Any,
    *,
    enabled: bool | None = None,
    mode: str | None = None,
    audit_mode: str | None = None,
) -> dict[str, Any]:
    enforcer = ensure_enforcer(kernel)
    enforcer.configure(enabled=enabled, mode=mode, audit_mode=audit_mode)
    if enabled is not None:
        setattr(kernel, "_xpatch_mcmac_enabled", bool(enabled))
    if mode is not None:
        setattr(kernel, "_xpatch_mcmac_mode", enforcer.mode)
    if audit_mode is not None:
        setattr(kernel, "_xpatch_mcmac_audit_mode", enforcer.audit_mode)
    return enforcer.status()


def status(kernel: Any) -> dict[str, Any]:
    return ensure_enforcer(kernel).status()


def set_module_type(
    kernel: Any, module_name: str, security_type: str
) -> dict[str, Any]:
    enforcer = ensure_enforcer(kernel)
    enforcer.context.set_type(module_name, security_type)
    return enforcer.status()


def clear_module_type(kernel: Any, module_name: str) -> dict[str, Any]:
    enforcer = ensure_enforcer(kernel)
    enforcer.context.clear_type(module_name)
    return enforcer.status()


def module_type(kernel: Any, module_name: str) -> str:
    return ensure_enforcer(kernel).context.get_type(module_name)


def set_object_type(
    kernel: Any, obj_class: str, obj_name: str, security_type: str
) -> dict[str, Any]:
    enforcer = ensure_enforcer(kernel)
    enforcer.context.set_object_type(obj_class, obj_name, security_type)
    return enforcer.status()


def clear_object_type(kernel: Any, obj_class: str, obj_name: str) -> dict[str, Any]:
    enforcer = ensure_enforcer(kernel)
    enforcer.context.clear_object_type(obj_class, obj_name)
    return enforcer.status()


def object_type(kernel: Any, obj_class: str, obj_name: str) -> str:
    return ensure_enforcer(kernel).context.get_object_type(obj_class, obj_name)


def set_permissive_type(
    kernel: Any, security_type: str, enabled: bool = True
) -> dict[str, Any]:
    enforcer = ensure_enforcer(kernel)
    enforcer.set_type_permissive(security_type, enabled=enabled)
    return enforcer.status()


def clear_permissive_type(kernel: Any, security_type: str) -> dict[str, Any]:
    enforcer = ensure_enforcer(kernel)
    enforcer.clear_type_permissive(security_type)
    return enforcer.status()


def clear_audit(kernel: Any) -> dict[str, Any]:
    enforcer = ensure_enforcer(kernel)
    enforcer.clear_audit()
    return enforcer.status()


def set_audit_mode(kernel: Any, audit_mode: str) -> dict[str, Any]:
    enforcer = ensure_enforcer(kernel)
    enforcer.configure(audit_mode=audit_mode)
    setattr(kernel, "_xpatch_mcmac_audit_mode", enforcer.audit_mode)
    return enforcer.status()


def _classify_client_method(name: str) -> str:
    return _TG_METHOD_CLASS.get(str(name), ObjectClass.TG_SEND.value)


def _has_explicit_context(enforcer: MacEnforcer, module_name: str) -> bool:
    return enforcer.context.has_type(module_name)


def install_hooks(kernel: Any) -> dict[str, Any]:
    enforcer = ensure_enforcer(kernel)
    if getattr(kernel, "_xpatch_mcmac_hooks_installed", False):
        return enforcer.status()
    try:
        import core.lib.loader.kernel_proxy as kernel_proxy
    except Exception:
        setattr(kernel, "_xpatch_mcmac_hooks_installed", False)
        return enforcer.status()

    original_get_module_kernel = getattr(kernel_proxy, "get_module_kernel", None)
    original_get_module_client = getattr(kernel_proxy, "get_module_client", None)
    original_wrap_event = getattr(kernel_proxy, "wrap_event_for_module", None)

    if not all(
        map(
            callable,
            (
                original_get_module_kernel,
                original_get_module_client,
                original_wrap_event,
            ),
        )
    ):
        raise RuntimeError("Incomplete MCUB kernel_proxy API")

    install_mcub(kernel, kernel_proxy, enforcer)

    if callable(original_get_module_kernel):

        def get_module_kernel_with_mcmac(
            k: Any, module_name: str, is_system: bool
        ) -> Any:
            explicit_context = _has_explicit_context(enforcer, module_name)
            effective_is_system = bool(is_system and not explicit_context)
            if k is kernel and not effective_is_system:
                enforcer.check_access(
                    module_name,
                    ObjectClass.KERNEL_ATTR.value,
                    Action.READ.value,
                    "kernel",
                )
            return original_get_module_kernel(k, module_name, effective_is_system)

        get_module_kernel_with_mcmac.__xpatch_mcmac_original__ = (
            original_get_module_kernel
        )
        kernel_proxy.get_module_kernel = get_module_kernel_with_mcmac

    if callable(original_get_module_client):

        def get_module_client_with_mcmac(
            k: Any, module_name: str, is_system: bool
        ) -> Any:
            explicit_context = _has_explicit_context(enforcer, module_name)
            effective_is_system = bool(is_system and not explicit_context)
            client = original_get_module_client(k, module_name, effective_is_system)
            if k is not kernel or effective_is_system:
                return client
            return _MacClientProxy(client, enforcer, module_name)

        get_module_client_with_mcmac.__xpatch_mcmac_original__ = (
            original_get_module_client
        )
        kernel_proxy.get_module_client = get_module_client_with_mcmac

    if callable(original_wrap_event):

        def wrap_event_with_mcmac(event: Any, module_name: str, k: Any) -> Any:
            if k is not kernel:
                return original_wrap_event(event, module_name, k)
            # Delivery is classified by MCUB before the shared event adapter.
            # Keep a quarantine gate for direct and legacy adapter calls.
            if enforcer.context.get_type(module_name) == "quarantine":
                enforcer.check_access(module_name, "event", "receive", "handler")
            wrapped = original_wrap_event(event, module_name, k)
            return _MacEventProxy(wrapped, enforcer, module_name)

        wrap_event_with_mcmac.__xpatch_mcmac_original__ = original_wrap_event
        kernel_proxy.wrap_event_for_module = wrap_event_with_mcmac

    _patch_imported_aliases(kernel_proxy)
    setattr(kernel, "_xpatch_mcmac_hooks_installed", True)
    return enforcer.status()


def _patch_imported_aliases(kernel_proxy: Any) -> None:
    replacements = {
        "get_module_kernel": getattr(kernel_proxy, "get_module_kernel", None),
        "get_module_client": getattr(kernel_proxy, "get_module_client", None),
        "wrap_event_for_module": getattr(kernel_proxy, "wrap_event_for_module", None),
        "get_module_db": getattr(kernel_proxy, "get_module_db", None),
        "get_module_config": getattr(kernel_proxy, "get_module_config", None),
    }
    originals = {
        name: getattr(wrapper, "__xpatch_mcmac_original__", None)
        for name, wrapper in replacements.items()
        if wrapper is not None
    }
    for module_name, module in list(sys.modules.items()):
        if not str(module_name).startswith("core."):
            continue
        for attr_name, wrapper in replacements.items():
            if wrapper is None or not hasattr(module, attr_name):
                continue
            current = getattr(module, attr_name, None)
            original = originals.get(attr_name)
            if original is None:
                continue
            if (
                current is original
                or getattr(current, "__xpatch_mcmac_original__", None) is original
            ):
                setattr(module, attr_name, wrapper)


class _MacClientProxy:
    def __init__(self, client: Any, enforcer: MacEnforcer, module_name: str) -> None:
        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_enforcer", enforcer)
        object.__setattr__(self, "_module_name", module_name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        client = object.__getattribute__(self, "_client")
        target = client if callable(client) else getattr(client, "client", None)
        if not callable(target):
            raise TypeError(f"{type(client).__name__!s} object is not callable")
        object.__getattribute__(self, "_enforcer").check_access(
            object.__getattribute__(self, "_module_name"),
            ObjectClass.NETWORK.value,
            Action.CONNECT.value,
            "client.__call__",
        )
        return target(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        attr = getattr(object.__getattribute__(self, "_client"), name)
        if callable(attr):
            obj_class = _classify_client_method(name)

            def wrapper(*args: Any, **kwargs: Any) -> Any:
                object.__getattribute__(self, "_enforcer").check_access(
                    object.__getattribute__(self, "_module_name"),
                    obj_class,
                    Action.EXECUTE.value,
                    name,
                )
                return attr(*args, **kwargs)

            return wrapper
        return attr


class _MacEventProxy:
    def __init__(self, event: Any, enforcer: MacEnforcer, module_name: str) -> None:
        object.__setattr__(self, "_event", event)
        object.__setattr__(self, "_enforcer", enforcer)
        object.__setattr__(self, "_module_name", module_name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Preserve callability of callable event adapters.

        Some runtimes use a callable as the event value (for example, a
        callback wrapper) rather than exposing only methods on an event
        instance.  Returning a proxy must not change that interface.
        """
        event = object.__getattribute__(self, "_event")
        if not callable(event):
            raise TypeError(f"{type(event).__name__!s} object is not callable")
        return event(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        attr = getattr(object.__getattribute__(self, "_event"), name)
        enforcer = object.__getattribute__(self, "_enforcer")
        module = object.__getattribute__(self, "_module_name")
        if (
            name == "client"
            and attr is not None
            and not isinstance(attr, _MacClientProxy)
        ):
            return _MacClientProxy(attr, enforcer, module)
        if name == "message" and not isinstance(attr, (str, bytes, _MacEventProxy)):
            if callable(getattr(attr, "reply", None)) or callable(
                getattr(attr, "delete", None)
            ):
                return _MacEventProxy(attr, enforcer, module)
        obj_class = _EVENT_METHOD_CLASS.get(name)
        if obj_class is None or not callable(attr):
            return attr

        def checked_event_method(*args: Any, **kwargs: Any) -> Any:
            # Check on invocation, not lookup: policy can change between calls.
            enforcer.check_access(
                module, obj_class, Action.EXECUTE.value, f"event.{name}"
            )
            return attr(*args, **kwargs)

        return checked_event_method
