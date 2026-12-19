"""Windows x64 renderer resources; no Android, ARM64 or x86 native runtime."""
from PyInstaller.utils.hooks import collect_data_files

datas = collect_data_files("webview", includes=[
    "js/*.js", "js/**/*.js", "lib/Microsoft.Web.WebView2.Core.dll",
    "lib/Microsoft.Web.WebView2.WinForms.dll", "lib/WebBrowserInterop.x64.dll",
    "lib/runtimes/win-x64/native/WebView2Loader.dll",
])
