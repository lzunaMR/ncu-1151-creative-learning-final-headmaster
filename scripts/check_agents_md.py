"""AGENTS.md 一致性檢查。

用法：python check_agents_md.py AGENTS.md --repo .
有錯誤（❌）時 exit code 為 1，可以直接當成 CI 的一個步驟。
"""
import argparse, difflib, fnmatch, os, re, sys

SECTIONS = {  # 必備段落 → 標題裡可接受的字
    "專案": ["專案"], "怎麼跑起來": ["跑起來"], "測試": ["測試"],
    "慣例": ["慣例"], "禁止事項": ["不可以", "禁止"], "不確定時": ["不確定", "求助"],
}
FORBIDDEN = {  # 禁止事項必含的四類 → 判定用的 regex
    "資料範圍": r"data/", "評測集凍結": r"tests/|評測集",
    "金鑰與個資": r"金鑰|個資|學號|姓名", "人類關卡": r"審核|審查|PR|人工",
}
SECRETS = [r"sk-[\w-]{16,}", r"(?i)\w*(key|token|secret|password)\w*\s*=\s*\S{8,}", r"(?<!\d)\d{9}(?!\d)"]
VOLATILE = [r"\d+\s*(題|個|筆|tokens?|秒)", r"\b[A-Za-z_]\w*\s*=\s*\d+"]
ONE_OFF = r"這次|這一次|先幫我|今天|暫時"
PATHLIKE = re.compile(r"^\.?[\w.-]+(/[\w.-]*)*$")


def load_repo(repo):
    paths = set()
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d != ".git"]
        rel = os.path.relpath(root, repo)
        for name in dirs + files:
            paths.add(os.path.normpath(os.path.join(rel, name)))
    ignore_file = os.path.join(repo, ".gitignore")
    ignored = []
    if os.path.exists(ignore_file):
        ignored = [l.strip().strip("/") for l in open(ignore_file, encoding="utf-8")
                   if l.strip() and not l.startswith("#")]
    return paths, ignored


def check(md_path, repo):
    issues = []  # (等級, 檢查, 行號, 訊息)
    add = lambda lv, kind, no, msg: issues.append((lv, kind, no, msg))
    if not os.path.exists(md_path):
        return [("❌", "檔案", 0, f"找不到 {md_path}")]
    lines = open(md_path, encoding="utf-8").read().splitlines()
    paths, ignored = load_repo(repo)

    def check_path(p, no):
        p = p.rstrip("/")
        if os.path.normpath(p) in paths or any(fnmatch.fnmatch(p, g) for g in ignored):
            return
        near = difflib.get_close_matches(os.path.normpath(p), paths, n=1, cutoff=0.8)
        add("❌", "路徑", no, f"`{p}` 不存在" + (f"，是不是 `{near[0]}`？" if near else ""))

    # 逐行掃描，記錄每行所在的段落與是否在程式碼區塊內
    section, in_code, seen, forbidden_text = None, False, set(), ""
    for no, line in enumerate(lines, 1):
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if not in_code and line.startswith("#"):
            title = line.lstrip("#").strip()
            section = next((k for k, words in SECTIONS.items() if any(w in title for w in words)), None)
            if section:
                seen.add(section)
            continue

        for pat in SECRETS:
            if m := re.search(pat, line):
                add("❌", "金鑰與個資", no, f"疑似金鑰或學號：{m[0][:12]}…，放 .env，不要進版控")
                break

        if in_code:
            cmd = line.split(" #")[0].split()
            if not cmd:
                continue
            if cmd[0] == "pytest" and not any(re.match(r"(.*/)?(test_\w+|\w+_test)\.py$", p) for p in paths):
                add("❌", "指令", no, "repo 裡沒有 test_*.py，`pytest` 什麼都不會測")
            if cmd[:2] == ["docker", "compose"] and not {"docker-compose.yml", "compose.yaml"} & paths:
                add("❌", "指令", no, "repo 裡沒有 docker-compose.yml")
            for t in cmd[1:]:
                if PATHLIKE.match(t) and ("/" in t or re.search(r"\.\w+$", t)):
                    check_path(t, no)
            continue

        if section == "禁止事項":
            forbidden_text += line + "\n"
        for p in re.findall(r"`([^`\s]+)`", line):
            if PATHLIKE.match(p) and ("/" in p or re.search(r"\.\w+$", p)):
                check_path(p, no)
        body = re.sub(r"`[^`]*`", "", re.sub(r"^\s*\d+\.\s", "", line))  # 去掉清單編號與行內程式碼
        if any(re.search(p, body) for p in VOLATILE):
            add("⚠️", "易變數值", no, f"「{line.strip()[:30]}」：數字會變，改寫成「見某個檔案」")
        if re.search(ONE_OFF, body):
            add("⚠️", "單次指示", no, f"「{line.strip()[:30]}」：這是這一次的指示，放提示，不放規矩檔")

    for s in SECTIONS:
        if s not in seen:
            add("❌", "必備段落", 0, f"缺少「{s}」段落")
    if "禁止事項" in seen:
        for name, pat in FORBIDDEN.items():
            if not re.search(pat, forbidden_text):
                add("❌", "禁止事項四類", 0, f"禁止事項沒有涵蓋「{name}」")
    return sorted(issues, key=lambda x: (x[2] == 0, x[2]))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?", default="AGENTS.md")
    ap.add_argument("--repo", default=".")
    a = ap.parse_args()
    issues = check(a.file, a.repo)
    for lv, kind, no, msg in issues:
        print(f"{lv} [{kind}] " + (f"第 {no} 行：" if no else "") + msg)
    errors = sum(lv == "❌" for lv, *_ in issues)
    print(f"\n結果：{errors} 個錯誤、{len(issues) - errors} 個警告" + ("　全綠 ✅" if not issues else ""))
    sys.exit(1 if errors else 0)
