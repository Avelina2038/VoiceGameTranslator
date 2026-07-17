import keyboard


class HotkeyManager:
    def __init__(self):
        self.current_hotkey = None

    def register(self, hotkey, callback):
        self.unregister()

        self.current_hotkey = hotkey
        keyboard.add_hotkey(hotkey, callback)

    def unregister(self):
        if self.current_hotkey:
            try:
                keyboard.remove_hotkey(self.current_hotkey)
            except Exception:
                pass

            self.current_hotkey = None