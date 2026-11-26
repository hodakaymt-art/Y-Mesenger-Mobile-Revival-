#!/usr/bin/env python3
"""
Y! Messenger Android 1.2.0 revival - APK patcher

  python patch_apk.py <input.apk> <server-ip> [output.apk]

  <input.apk>  the original APK (com.yahoo.mobile.client.android.im 1.2.0) or an APK
               that was already patched by this script (then only the IP is replaced)
  <server-ip>  IP address of the PC that runs ymrevival_server.py, e.g. 192.168.11.23

What it does
  * the login (pwtoken) URL becomes  http://<server-ip>/config/...   (instead of https://login.yahoo.com)
  * the REST server (proton) becomes <server-ip>
  * both can still be overridden by  /sdcard/Yahoo!/Messenger/Debug/config.properties
      yimServerOverride / loginServerOverride / loginScheme
  * the result is re-signed with a debug key (uninstall the original app first)

Needs: Python 3, Java (JRE 8+ is fine; `java -version` must work) and internet access
on the first run (apktool and uber-apk-signer are downloaded from GitHub into ./tools).
"""
import os, re, shutil, subprocess, sys, tempfile, urllib.request

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools")
DOWNLOADS = {
    "apktool.jar": "https://github.com/iBotPeaches/Apktool/releases/download/v2.9.3/apktool_2.9.3.jar",
    "uber-apk-signer.jar": "https://github.com/patrickfav/uber-apk-signer/releases/download/v1.3.0/uber-apk-signer-1.3.0.jar",
}

CFG_SMALI = """.class public Lcom/ymrevival/Cfg;
.super Ljava/lang/Object;

.method public static host()Ljava/lang/String;
    .locals 2
    const-string v0, "loginServerOverride"
    const-string v1, "%(ip)s"
    invoke-static {v0, v1}, Lcom/yahoo/mobile/client/share/debug/ExternalConfigBase;->getProperty(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v0
    return-object v0
.end method

.method public static scheme()Ljava/lang/String;
    .locals 2
    const-string v0, "loginScheme"
    const-string v1, "http"
    invoke-static {v0, v1}, Lcom/yahoo/mobile/client/share/debug/ExternalConfigBase;->getProperty(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v0
    return-object v0
.end method

.method public static schemeUrl()Ljava/lang/String;
    .locals 2
    invoke-static {}, Lcom/ymrevival/Cfg;->scheme()Ljava/lang/String;
    move-result-object v0
    const-string v1, "://"
    invoke-virtual {v0, v1}, Ljava/lang/String;->concat(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v0
    return-object v0
.end method
"""

SERVER_OVERRIDE_OLD = """    .locals 1

    .prologue
    .line 80
    const-string v0, "yimServerOverride"

    invoke-static {v0}, Lcom/yahoo/mobile/client/share/debug/ExternalConfigBase;->getProperty(Ljava/lang/String;)Ljava/lang/String;
"""
SERVER_OVERRIDE_NEW = """    .locals 2

    .prologue
    .line 80
    const-string v0, "yimServerOverride"

    const-string v1, "%(ip)s"

    invoke-static {v0, v1}, Lcom/yahoo/mobile/client/share/debug/ExternalConfigBase;->getProperty(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
"""

def die(msg):
    print("ERROR:", msg)
    sys.exit(1)

def run(cmd):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    if r.returncode != 0:
        print(r.stdout)
        die("command failed: " + " ".join(cmd[:3]) + " ...")
    return r.stdout

def ensure_tools():
    try:
        subprocess.run(["java", "-version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=True)
    except Exception:
        die("Java was not found. Install a JRE (e.g. Temurin 17) and make sure `java -version` works.")
    os.makedirs(TOOLS, exist_ok=True)
    for name, url in DOWNLOADS.items():
        path = os.path.join(TOOLS, name)
        if not os.path.exists(path) or os.path.getsize(path) < 100000:
            print("downloading", name, "...")
            try:
                urllib.request.urlretrieve(url, path)
            except Exception as e:
                die("could not download %s (%s). Download it manually from %s and put it in %s" % (name, e, url, TOOLS))

def read(p):
    with open(p, encoding="utf-8", newline="") as f:
        return f.read()

def write(p, s):
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(s)

def replace_once(s, old, new, what):
    if s.count(old) != 1:
        die("unexpected APK contents (%s): expected exactly one match, found %d" % (what, s.count(old)))
    return s.replace(old, new)

def patch_sources(src, ip):
    cfg_path = os.path.join(src, "smali", "com", "ymrevival", "Cfg.smali")
    ext_path = os.path.join(src, "smali", "com", "yahoo", "messenger", "android", "share", "debug", "ExternalConfig.smali")
    acc_path = os.path.join(src, "smali", "com", "yahoo", "mobile", "client", "share", "account", "AccountManager$Account.smali")
    for p in (ext_path, acc_path):
        if not os.path.exists(p):
            die("this does not look like Y! Messenger for Android 1.2.0 (missing %s)" % os.path.basename(p))

    if os.path.exists(cfg_path):                      # already patched: just change the IP
        print("APK is already patched - replacing the IP only")
        s = read(cfg_path)
        s, n = re.subn(r'(const-string v1, ")[^"]*(")(?=\s+invoke-static \{v0, v1\}[^\n]*getProperty)',
                       lambda m: m.group(1) + ip + m.group(2), s, count=1)
        # the first getProperty is host(); scheme() keeps "http"
        write(cfg_path, s)
        e = read(ext_path)
        e, n2 = re.subn(r'(const-string v0, "yimServerOverride"\s+const-string v1, ")[^"]*(")',
                        lambda m: m.group(1) + ip + m.group(2), e)
        if n2 != 1:
            die("could not find yimServerOverride in an already patched APK")
        write(ext_path, e)
        return

    os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
    write(cfg_path, CFG_SMALI % {"ip": ip})

    e = read(ext_path)
    e = replace_once(e, SERVER_OVERRIDE_OLD, SERVER_OVERRIDE_NEW % {"ip": ip}, "yimServerOverride")
    write(ext_path, e)

    a = read(acc_path)
    scheme_url = "    invoke-static {}, Lcom/ymrevival/Cfg;->schemeUrl()Ljava/lang/String;\n    move-result-object v9\n"
    host9 = "    invoke-static {}, Lcom/ymrevival/Cfg;->host()Ljava/lang/String;\n    move-result-object v9\n"
    scheme10 = "    invoke-static {}, Lcom/ymrevival/Cfg;->scheme()Ljava/lang/String;\n    move-result-object v10\n"
    host11 = "    invoke-static {}, Lcom/ymrevival/Cfg;->host()Ljava/lang/String;\n    move-result-object v11\n"
    nl = "\r\n" if "\r\n" in a else "\n"
    fix = lambda t: t.replace("\n", nl)
    a = replace_once(a, '    const-string v9, "https://"' + nl, fix(scheme_url), "https:// (pwtoken_get)")
    a = replace_once(a, '    const-string v9, "login.yahoo.com"' + nl, fix(host9), "login host (pwtoken_get)")
    a = replace_once(a, '    const-string v10, "https"' + nl, fix(scheme10), "https (pwtoken_login)")
    a = replace_once(a, '    const-string v11, "login.yahoo.com"' + nl, fix(host11), "login host (pwtoken_login)")
    write(acc_path, a)

def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    apk_in, ip = sys.argv[1], sys.argv[2]
    apk_out = sys.argv[3] if len(sys.argv) > 3 else "Y_Messenger_Android_%s.apk" % ip
    if not os.path.isfile(apk_in):
        die("input APK not found: " + apk_in)
    if not re.fullmatch(r"[A-Za-z0-9.\-]+(:\d+)?", ip):
        die("server address looks wrong: " + ip)
    ensure_tools()
    apktool = os.path.join(TOOLS, "apktool.jar")
    signer = os.path.join(TOOLS, "uber-apk-signer.jar")

    work = tempfile.mkdtemp(prefix="ympatch_")
    try:
        src = os.path.join(work, "src")
        print("decoding APK ...")
        run(["java", "-jar", apktool, "d", "-f", "-o", src, apk_in])
        print("patching ...")
        patch_sources(src, ip)
        print("building APK ...")
        unsigned = os.path.join(work, "unsigned.apk")
        run(["java", "-jar", apktool, "b", "-o", unsigned, src])
        print("signing ...")
        outdir = os.path.join(work, "signed")
        run(["java", "-jar", signer, "-a", unsigned, "--allowResign", "-o", outdir])
        signed = [f for f in os.listdir(outdir) if f.endswith("Signed.apk")]
        if not signed:
            die("signing failed")
        shutil.copyfile(os.path.join(outdir, signed[0]), apk_out)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("done ->", apk_out)
    print("Uninstall the original Yahoo Messenger first if the signature differs, then install this APK.")

if __name__ == "__main__":
    main()
