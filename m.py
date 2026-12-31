import tkinter as tk
import random

class PrankScreen:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("SYSTEM_ALERT")
        self.root.configure(bg="#05060a")

        # وضع ملء الشاشة مع إمكانية الخروج السريع بـ ESC
        self.root.attributes("-fullscreen", True)
        self.root.bind("<Escape>", lambda e: self.root.destroy())

        self.bg = "#05060a"
        self.crimson = "#c1121f"
        self.silver = "#d8dee9"
        self.muted = "#6c757d"

        self.top_bar = tk.Label(
            root,
            text="NODE // 127.0.0.1   |   ESC TO EXIT",
            bg=self.bg,
            fg=self.muted,
            font=("Consolas", 11),
            anchor="w",
        )
        self.top_bar.pack(fill="x", padx=28, pady=(22, 0))

        self.canvas = tk.Canvas(
            root, bg=self.bg, highlightthickness=0
        )
        self.canvas.pack(fill="both", expand=True)

        self.title_label = tk.Label(
            root,
            text="",
            bg=self.bg,
            fg=self.crimson,
            font=("Consolas", 48, "bold"),
        )
        self.title_label.place(relx=0.5, rely=0.33, anchor="center")

        self.log_label = tk.Label(
            root,
            text="",
            bg=self.bg,
            fg=self.silver,
            font=("Consolas", 16),
            justify="center",
        )
        self.log_label.place(relx=0.5, rely=0.47, anchor="center")

        self.progress_var = tk.StringVar(value="[                    ] 0%")
        self.progress_label = tk.Label(
            root,
            textvariable=self.progress_var,
            bg=self.bg,
            fg="#8b0000",
            font=("Consolas", 20, "bold"),
        )
        self.progress_label.place(relx=0.5, rely=0.58, anchor="center")

        self.exit_btn = tk.Button(
            root,
            text="إغلاق النافذة",
            command=self.root.destroy,
            bg="#11131a",
            fg=self.silver,
            activebackground="#1d212e",
            activeforeground="#ffffff",
            relief="flat",
            font=("Consolas", 12),
            padx=18,
            pady=8,
        )

        self.lines = [
            "Bypassing local sandbox... OK",
            "Enumerating dummy packets... OK",
            "Injecting dramatic terminal flicker... OK",
            "Calculating prank impact... 100%",
        ]
        self.line_idx = 0
        self.pct = 0

        self.animate_grid()
        self.type_title("تم اختراقك", 0)

    def animate_grid(self):
        self.canvas.delete("fx")
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        if w > 1 and h > 1:
            for _ in range(18):
                x = random.randint(0, w)
                y = random.randint(0, h)
                length = random.randint(20, 90)
                color = "#1f090d" if random.random() < 0.7 else "#3a0c14"
                self.canvas.create_line(
                    x, y, x + length, y, fill=color, width=1, tags="fx"
                )
        self.root.after(140, self.animate_grid)

    def type_title(self, text: str, idx: int):
        if idx <= len(text):
            # وميض خفيف للون الأحمر
            self.title_label.config(
                text=text[:idx],
                fg=self.crimson if idx % 2 == 0 else "#ff2a3c",
            )
            self.root.after(130, lambda: self.type_title(text, idx + 1))
        else:
            self.run_logs()

    def run_logs(self):
        if self.line_idx < len(self.lines):
            self.log_label.config(text=self.lines[self.line_idx])
            self.line_idx += 1
            self.root.after(750, self.run_logs)
        else:
            self.run_progress()

    def run_progress(self):
        if self.pct <= 100:
            filled = int(self.pct / 5)
            bar = "#" * filled + "-" * (20 - filled)
            self.progress_var.set(f"[{bar}] {self.pct}%")
            self.pct += random.choice([4, 7, 11])
            self.root.after(160, self.run_progress)
        else:
            self.progress_var.set("[####################] 100%")
            self.title_label.config(text="مقلب يا وحش 😄", fg="#e5e5e5")
            self.log_label.config(
                text="ولا ملف انلمس ولا اتصال صار — مجرد نافذة Tkinter وهمية.",
                fg="#adb5bd",
            )
            self.exit_btn.place(relx=0.5, rely=0.72, anchor="center")


if __name__ == "__main__":
    root = tk.Tk()
    app = PrankScreen(root)
    root.mainloop()