"""Windows UIA adapter. Only interact with an unambiguous Gemini.exe window."""
from pathlib import Path


class GeminiApp:
    def window(self):
        import psutil
        from pywinauto import Desktop
        matches = []
        for win in Desktop(backend="uia").windows(visible_only=True):
            try:
                exe = psutil.Process(win.process_id()).exe()
                if Path(exe).name.lower() == "gemini.exe" and win.is_enabled():
                    self.edit_box(win)
                    matches.append(win)
            except (psutil.Error, ValueError):
                continue
        if len(matches) != 1:
            raise ValueError("Open exactly one unlocked Gemini.exe chat window")
        return matches[0]

    def edit_box(self, win):
        editors = [e for e in win.descendants(control_type="Edit")
                   if "ql-editor" in e.class_name().split() and e.is_visible() and e.is_enabled()]
        if len(editors) != 1:
            raise ValueError("Expected one Gemini ql-editor")
        return editors[0]

    def is_generating(self, win):
        return any(b.element_info.name.strip().casefold() in
                   {"stop", "stop generating", "stop response", "停止", "停止回答", "停止生成"}
                   for b in win.descendants(control_type="Button") if b.is_visible())

    def approval_buttons(self, container):
        buttons = {}
        for c in container.descendants(control_type="Button"):
            if c.is_visible() and c.is_enabled():
                buttons.setdefault(c.element_info.name.strip().casefold(), []).append(c)
        deny = {"不允许", "拒绝", "don't allow", "don’t allow", "deny", "decline"}
        if not deny.intersection(buttons):
            return []
        for labels in (("在此对话中允许", "allow for this chat"),
                       ("允许一次", "allow once"), ("允许", "allow", "批准", "approve")):
            matches = [c for label in labels for c in buttons.get(label, [])]
            if matches:
                return matches
        return []

    def approval_pending(self, win):
        return bool(self.approval_buttons(win))

    def approve_current(self, win, key, seen, expires):
        import re
        import time
        docs = win.descendants(control_type="Document")
        candidates = []
        for doc in docs:
            buttons = self.approval_buttons(doc)
            if not buttons:
                continue
            text = doc.iface_text.DocumentRange.GetText(-1)
            ids = re.findall(r"任务编号\s+([a-f0-9]{32})", text)
            if (not ids or ids[-1] != key or "END_"+key in text
                    or f".gemini-task/{key}/brief.md" not in text):
                continue
            candidates.extend((doc, button) for button in buttons)
        if len(candidates) != 1:
            return False
        doc, button = candidates[0]
        identity = tuple(button.element_info.element.GetRuntimeId())
        if not identity or identity in seen:
            return False
        current = doc.iface_text.DocumentRange.GetText(-1)
        ids = re.findall(r"任务编号\s+([a-f0-9]{32})", current)
        if (not ids or ids[-1] != key or "END_"+key in current or
                f".gemini-task/{key}/brief.md" not in current or
                not button.is_enabled() or not button.is_visible() or time.time() >= expires):
            return False
        seen.add(identity)
        button.iface_invoke.Invoke()
        return True

    def document_text(self, win):
        texts = []
        for doc in win.descendants(control_type="Document"):
            try:
                texts.append(doc.iface_text.DocumentRange.GetText(-1))
            except (AttributeError, NotImplementedError):
                continue
        if not texts:
            raise ValueError("Gemini UIA document unavailable")
        return max(texts, key=len)


class PreflightError(ValueError):
    """No request sent. The caller can correct desktop state."""


def controls(win, names):
    return [e for e in win.descendants() if e.element_info.control_type in
            ("Button", "TabItem", "RadioButton", "MenuItem", "ListItem", "ComboBox")
            and e.is_visible() and e.is_enabled() and e.element_info.name.strip() in names]


def selected(control):
    element = control.element_info.element
    # UIA SelectionItem.IsSelected, Toggle.ToggleState and LegacyIAccessible.State
    for supported, prop in ((30036, 30079), (30041, 30086)):
        if element.GetCurrentPropertyValue(supported):
            return element.GetCurrentPropertyValue(prop) == 1
    state = element.GetCurrentPropertyValue(30096)
    return isinstance(state, int) and bool(state & (2 | 16))


def activate(control):
    if control.element_info.element.GetCurrentPropertyValue(30036):
        control.iface_selection_item.Select()
    elif control.element_info.element.GetCurrentPropertyValue(30041):
        control.iface_toggle.Toggle()
    else:
        control.iface_invoke.Invoke()


def exact_folder(control, root):
    from pathlib import PureWindowsPath
    element = control.element_info.element
    paths = set()
    for value in (control.element_info.name, element.CurrentHelpText,
                  element.GetCurrentPropertyValue(30045)):
        if isinstance(value, str):
            path = PureWindowsPath(value.strip())
            if path.is_absolute():
                paths.add(path)
    if paths == {PureWindowsPath(root)}:
        return True
    if len(paths) != 1 or len(root.drive) != 2 or not root.is_dir():
        return False
    from bridge import direct_path
    return direct_path(root) and paths == {PureWindowsPath(root.resolve(strict=True))}


def menu_matches(name, root):
    prefix = root.name + " "
    if not name.startswith(prefix):
        return False
    raw = name[len(prefix):].strip()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        return False
    if candidate == root:
        return True
    from bridge import direct_path
    return (len(root.drive) == 2 and root.is_dir() and direct_path(root)
            and candidate == root.resolve(strict=True))


class ProjectUI:
    def __init__(self, win, mode, root):
        self.win = win
        self.root = root
        self.names = ("任务", "Task", "Tasks") if mode == "task" else ("对话", "Chat")

    def mode(self):
        matches = controls(self.win, self.names)
        if len(matches) != 1:
            raise PreflightError("Cannot identify mode selector")
        return matches[0]

    def folder(self, choose=False):
        import time
        buttons = [c for c in self.win.descendants(control_type="Button")
                   if "folder-chip" in c.class_name().split() and c.is_visible()]
        if len(buttons) != 1:
            return self.bound_static()
        toggle = buttons[0].iface_expand_collapse
        if toggle.CurrentExpandCollapseState == 0:
            toggle.Expand()
        time.sleep(.55)
        try:
            rows = [c for c in self.win.descendants(control_type="ListItem")
                    if "folder-menu-item" in c.class_name().split() and c.is_visible()]
            matches = [c for c in rows if menu_matches(c.element_info.name, self.root)]
            if len(matches) != 1:
                return False
            selected_rows = [c for c in rows if "selected=true" in
                             c.element_info.element.GetCurrentPropertyValue(30102).split(";")]
            if selected_rows == matches and buttons[0].element_info.name == self.root.name:
                return True
            if choose:
                extras = [c for c in selected_rows if c not in matches]
                target = extras[0] if extras else matches[0]
                if not extras and target in selected_rows:
                    return False
                if extras:
                    target.iface_invoke.Invoke()
                else:
                    activate(target)
                time.sleep(.6)
            return False
        finally:
            if toggle.CurrentExpandCollapseState == 1:
                toggle.Collapse()
                time.sleep(.25)

    def bound_static(self):
        return len([c for c in controls(self.win, (self.root.name, str(self.root)))
                    if c.element_info.control_type in ("Button", "ComboBox")
                    and exact_folder(c, self.root)]) == 1

    def verify(self):
        # Existing task conversations hide the mode switch. Caller verifies
        # the prior completed response markers before entering this path.
        resumed = getattr(self, "resume", False) and self.root and not controls(self.win, self.names)
        if not resumed and not selected(self.mode()):
            raise PreflightError("Mode not confirmed")
        if self.root and not self.folder():
            raise PreflightError("Cannot confirm exact project folder")

    def prepare(self, resume=False):
        import time
        self.resume = resume
        if not resume:
            mode = self.mode()
            if not selected(mode):
                activate(mode)
                time.sleep(1)
            if self.root and selected(self.mode()):
                for _ in range(6):
                    if self.folder(choose=True):
                        break
        self.verify()
