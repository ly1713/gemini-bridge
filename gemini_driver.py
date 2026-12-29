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
