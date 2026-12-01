"""
Web Pages to PDF
- Any number of URLs
- Pick elements to click with the mouse (recorded per domain)
- Uses a REAL visible Chrome (own profile, no automation flags) to reduce "Access Denied"
- Page is frozen with Page.captureSnapshot (MHTML) and printed to PDF in a local headless Chrome

pip install selenium
"""
import base64, json, os, re, subprocess, tempfile, threading, time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urlparse

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By

PORT = 9223
HOME = os.path.expanduser("~")
PROFILE = os.path.join(HOME, ".web2pdf_chrome_profile")
STEPS_FILE = os.path.join(HOME, ".web2pdf_steps.json")
CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]

PICKER_JS = r"""
(function(){
  if (window.__pk) return;
  window.__pk = {steps: []};
  const box = document.createElement('div');
  box.style.cssText = 'position:fixed;pointer-events:none;border:2px solid #e53935;' +
    'background:rgba(229,57,53,.15);z-index:2147483647;display:none';
  document.documentElement.appendChild(box);
  function uniq(s){ try { return document.querySelectorAll(s).length === 1; } catch(e){ return false; } }
  function css(el){
    if (el.id && uniq('#' + CSS.escape(el.id))) return '#' + CSS.escape(el.id);
    for (const a of ['data-testid','data-test','aria-label','name']) {
      const v = el.getAttribute && el.getAttribute(a);
      if (v) {
        const s = el.tagName.toLowerCase() + '[' + a + '="' + v.replace(/"/g, '\\"') + '"]';
        if (uniq(s)) return s;
      }
    }
    const parts = []; let n = el;
    while (n && n.nodeType === 1 && n !== document.body && parts.length < 8) {
      let p = n.tagName.toLowerCase(); const par = n.parentElement;
      if (par) {
        const sib = [...par.children].filter(c => c.tagName === n.tagName);
        if (sib.length > 1) p += ':nth-of-type(' + (sib.indexOf(n) + 1) + ')';
      }
      parts.unshift(p); n = par;
      const s = parts.join(' > ');
      if (uniq(s)) return s;
    }
    return parts.join(' > ');
  }
  function target(e){
    return e.target.closest('button,a,[role=button],[role=tab],summary,label') || e.target;
  }
  document.addEventListener('mousemove', e => {
    const r = target(e).getBoundingClientRect();
    box.style.display = 'block';
    box.style.left = r.left + 'px'; box.style.top = r.top + 'px';
    box.style.width = r.width + 'px'; box.style.height = r.height + 'px';
  }, true);
  // the click is recorded AND passes through, so the page advances to the next state
  document.addEventListener('click', e => {
    const t = target(e);
    window.__pk.steps.push({css: css(t), text: (t.innerText || '').trim().slice(0, 80)});
  }, true);
})();
"""

OFF_JS = "var b=document.querySelectorAll('div');if(window.__pk){window.__pk.steps=[];}"


def xpath_literal(t):
    if "'" not in t:
        return "'" + t + "'"
    if '"' not in t:
        return '"' + t + '"'
    return "concat('" + t.replace("'", "',\"'\",'") + "')"


class App:
    def __init__(self, root):
        self.root = root
        root.title("Web Pages to PDF")
        root.geometry("980x680")
        self.driver = None
        self.headless = None
        self.recording = False
        self.steps = []
        self.steps_db = self.load_steps()

        self.wait_var = tk.StringVar(value="6")
        self.delay_var = tk.StringVar(value="1.5")
        self.out_var = tk.StringVar(value=os.path.join(HOME, "Documents", "PDFs"))

        main = ttk.Frame(root, padding=8)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=3)
        main.columnconfigure(1, weight=2)
        main.rowconfigure(1, weight=1)

        # URLs
        ttk.Label(main, text="URLs (one per line)").grid(row=0, column=0, sticky="w")
        self.url_text = tk.Text(main, height=12, wrap="none")
        self.url_text.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        self.url_text.bind("<FocusOut>", lambda e: self.refresh_steps())
        bu = ttk.Frame(main)
        bu.grid(row=2, column=0, sticky="w", pady=4)
        ttk.Button(bu, text="Load from .txt", command=self.load_urls).pack(side="left")
        ttk.Button(bu, text="Clear", command=lambda: self.url_text.delete("1.0", "end")).pack(side="left", padx=4)

        # Steps
        self.steps_label = ttk.Label(main, text="Click steps")
        self.steps_label.grid(row=0, column=1, sticky="w")
        self.steps_list = tk.Listbox(main, height=12, exportselection=False)
        self.steps_list.grid(row=1, column=1, sticky="nsew")
        bs = ttk.Frame(main)
        bs.grid(row=2, column=1, sticky="w", pady=4)
        self.rec_btn = ttk.Button(bs, text="● Record clicks", command=self.toggle_record)
        self.rec_btn.pack(side="left")
        ttk.Button(bs, text="Up", width=4, command=lambda: self.move(-1)).pack(side="left", padx=2)
        ttk.Button(bs, text="Down", width=5, command=lambda: self.move(1)).pack(side="left")
        ttk.Button(bs, text="Delete", command=self.delete_step).pack(side="left", padx=2)

        # Options (collapsed by default)
        self.opt_open = False
        self.opt_btn = ttk.Button(main, text="▸ Options", command=self.toggle_options)
        self.opt_btn.grid(row=3, column=0, sticky="w")
        self.opt_frame = ttk.Frame(main)
        ttk.Label(self.opt_frame, text="Wait after page load (s)").grid(row=0, column=0, sticky="w")
        ttk.Entry(self.opt_frame, textvariable=self.wait_var, width=6).grid(row=0, column=1, padx=4)
        ttk.Label(self.opt_frame, text="Wait after each click (s)").grid(row=0, column=2, sticky="w", padx=(12, 0))
        ttk.Entry(self.opt_frame, textvariable=self.delay_var, width=6).grid(row=0, column=3, padx=4)

        # Output + start
        bo = ttk.Frame(main)
        bo.grid(row=5, column=0, columnspan=2, sticky="ew", pady=6)
        bo.columnconfigure(1, weight=1)
        ttk.Label(bo, text="Save to").grid(row=0, column=0)
        ttk.Entry(bo, textvariable=self.out_var).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(bo, text="Browse", command=self.browse).grid(row=0, column=2)
        ttk.Button(bo, text="Open folder", command=lambda: os.startfile(self.out_var.get())
                   if os.path.isdir(self.out_var.get()) else None).grid(row=0, column=3, padx=4)
        self.start_btn = ttk.Button(bo, text="Start", command=self.start)
        self.start_btn.grid(row=0, column=4)

        self.log_box = tk.Text(main, height=10, state="disabled")
        self.log_box.grid(row=6, column=0, columnspan=2, sticky="nsew")
        main.rowconfigure(6, weight=1)

    # ---------- helpers ----------
    def log(self, msg):
        def _do():
            self.log_box.config(state="normal")
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
            self.log_box.config(state="disabled")
        self.root.after(0, _do)

    def urls(self):
        return [u.strip() for u in self.url_text.get("1.0", "end").splitlines() if u.strip().startswith("http")]

    def domain(self):
        u = self.urls()
        return urlparse(u[0]).netloc if u else ""

    def load_steps(self):
        try:
            with open(STEPS_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def save_steps(self):
        d = self.domain()
        if d:
            self.steps_db[d] = self.steps
            with open(STEPS_FILE, "w", encoding="utf-8") as f:
                json.dump(self.steps_db, f, ensure_ascii=False, indent=1)

    def refresh_steps(self):
        d = self.domain()
        self.steps = list(self.steps_db.get(d, []))
        self.steps_label.config(text=f"Click steps for {d}" if d else "Click steps")
        self.steps_list.delete(0, "end")
        for s in self.steps:
            self.steps_list.insert("end", f"{s['text'] or '(no text)'}   [{s['css'][:50]}]")

    def add_step(self, s):
        self.steps.append(s)
        self.steps_list.insert("end", f"{s['text'] or '(no text)'}   [{s['css'][:50]}]")
        self.save_steps()

    def delete_step(self):
        sel = self.steps_list.curselection()
        if sel:
            del self.steps[sel[0]]
            self.save_steps()
            self.refresh_steps()

    def move(self, d):
        sel = self.steps_list.curselection()
        if not sel:
            return
        i, j = sel[0], sel[0] + d
        if 0 <= j < len(self.steps):
            self.steps[i], self.steps[j] = self.steps[j], self.steps[i]
            self.save_steps()
            self.refresh_steps()
            self.steps_list.selection_set(j)

    def toggle_options(self):
        self.opt_open = not self.opt_open
        if self.opt_open:
            self.opt_frame.grid(row=4, column=0, columnspan=2, sticky="w")
            self.opt_btn.config(text="▾ Options")
        else:
            self.opt_frame.grid_forget()
            self.opt_btn.config(text="▸ Options")

    def browse(self):
        p = filedialog.askdirectory()
        if p:
            self.out_var.set(p)

    def load_urls(self):
        p = filedialog.askopenfilename(filetypes=[("Text", "*.txt")])
        if p:
            with open(p, encoding="utf-8") as f:
                self.url_text.insert("end", f.read().strip() + "\n")
            self.refresh_steps()

    # ---------- browser ----------
    def get_driver(self):
        if self.driver:
            try:
                self.driver.title
                return self.driver
            except Exception:
                self.driver = None
        chrome = next((p for p in CHROME_PATHS if os.path.exists(p)), None)
        if not chrome:
            raise RuntimeError("Google Chrome was not found.")
        # Real Chrome, normal window, own profile. No automation flags.
        subprocess.Popen([chrome, f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}",
                          "--no-first-run", "--no-default-browser-check", "about:blank"])
        time.sleep(3)
        o = Options()
        o.debugger_address = f"127.0.0.1:{PORT}"
        self.driver = webdriver.Chrome(options=o)
        return self.driver

    def get_headless(self):
        if self.headless:
            return self.headless
        o = Options()
        o.add_argument("--headless=new")
        o.add_argument("--window-size=1600,1200")
        self.headless = webdriver.Chrome(options=o)
        return self.headless

    # ---------- recording ----------
    def toggle_record(self):
        if self.recording:
            self.recording = False
            self.rec_btn.config(text="● Record clicks")
            return
        urls = self.urls()
        if not urls:
            messagebox.showinfo("Record", "Add at least one URL first.")
            return
        self.refresh_steps()
        self.steps = []          # start a fresh recording for this domain
        self.steps_list.delete(0, "end")
        self.recording = True
        self.rec_btn.config(text="■ Stop recording")
        threading.Thread(target=self.record_loop, args=(urls[0],), daemon=True).start()

    def record_loop(self, url):
        try:
            d = self.get_driver()
            d.get(url)
            self.log("Recording: click the elements in the Chrome window, in order. Press Stop when done.")
            while self.recording:
                try:
                    d.execute_script(PICKER_JS)
                    for s in d.execute_script("return window.__pk.steps.splice(0)"):
                        self.root.after(0, self.add_step, s)
                except Exception:
                    pass
                time.sleep(0.4)
            try:
                d.execute_script("window.__pk=undefined")
            except Exception:
                pass
        except Exception as e:
            self.log("Record error: " + str(e))
            self.recording = False

    # ---------- running ----------
    def start(self):
        urls = self.urls()
        if not urls:
            return
        self.recording = False
        self.start_btn.config(state="disabled")
        threading.Thread(target=self.process, args=(urls, self.out_var.get()), daemon=True).start()

    def process(self, urls, out):
        os.makedirs(out, exist_ok=True)
        try:
            d = self.get_driver()
            for i, url in enumerate(urls, 1):
                try:
                    self.log(f"[{i}/{len(urls)}] {url}")
                    d.get(url)
                    self.wait_ready(d)
                    self.wait_not_denied(d)
                    time.sleep(float(self.wait_var.get()))
                    for s in self.steps_db.get(urlparse(url).netloc, []):
                        self.click_step(d, s)
                    name = self.file_name(url)
                    self.save_pdf(d, os.path.join(out, name + ".pdf"))
                    self.log(f"    saved {name}.pdf")
                except Exception as e:
                    self.log("    FAILED: " + str(e))
        except Exception as e:
            self.log("Error: " + str(e))
        self.log("Done.")
        self.root.after(0, lambda: self.start_btn.config(state="normal"))

    @staticmethod
    def file_name(url):
        seg = urlparse(url).path.rstrip("/").split("/")[-1] or urlparse(url).netloc
        return re.sub(r'[\\/:*?"<>|]', "_", seg)

    @staticmethod
    def wait_ready(d):
        for _ in range(60):
            if d.execute_script("return document.readyState") == "complete":
                return
            time.sleep(0.5)

    def wait_not_denied(self, d):
        for n in range(60):
            try:
                body = d.find_element(By.TAG_NAME, "body").text[:400]
            except Exception:
                body = ""
            if "access denied" not in (d.title + " " + body).lower():
                return
            if n == 0:
                self.log("    Access Denied page. Refresh/solve it in the Chrome window (waiting up to 2 min)...")
            time.sleep(2)
        raise RuntimeError("still Access Denied")

    def click_step(self, d, s):
        el = None
        for _ in range(20):
            try:
                found = d.find_elements(By.CSS_SELECTOR, s["css"])
            except Exception:
                found = []
            if not found and s.get("text"):
                xp = ("//*[self::button or self::a or self::summary or @role='button' or @role='tab']"
                      f"[contains(normalize-space(.), {xpath_literal(s['text'])})]")
                found = d.find_elements(By.XPATH, xp)
            if found:
                el = found[0]
                break
            time.sleep(0.5)
        if not el:
            self.log(f"    step not found: {s.get('text') or s['css']}")
            return
        d.execute_script("arguments[0].scrollIntoView({block:'center'})", el)
        try:
            el.click()
        except Exception:
            d.execute_script("arguments[0].click()", el)
        time.sleep(float(self.delay_var.get()))

    def save_pdf(self, d, path):
        mhtml = d.execute_cdp_cmd("Page.captureSnapshot", {"format": "mhtml"})["data"]
        tmp = os.path.join(tempfile.gettempdir(), "w2p_snapshot.mhtml")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(mhtml)
        h = self.get_headless()
        h.get("file:///" + tmp.replace("\\", "/"))
        time.sleep(1.5)
        pdf = h.execute_cdp_cmd("Page.printToPDF", {
            "printBackground": True, "paperWidth": 8.27, "paperHeight": 11.69})
        with open(path, "wb") as f:
            f.write(base64.b64decode(pdf["data"]))


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
