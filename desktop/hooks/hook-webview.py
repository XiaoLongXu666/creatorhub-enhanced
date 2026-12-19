"""WebView2 renderer resources required by the pinned pywebview wheel."""
from PyInstaller.utils.hooks import collect_data_files

datas = collect_data_files("webview", includes=[
    "js/*.js", "js/**/*.js", "lib/Microsoft.Web.WebView2.Core.dll",
    "lib/Microsoft.Web.WebView2.WinForms.dll", "lib/WebBrowserInterop.x64.dll",
    "lib/runtimes/win-x64/native/WebView2Loader.dll",
    # pywebview 6.2.1 probes all three RID directories during initialization,
    # even on x64. These are small vendor loaders, not additional browsers.
    "lib/runtimes/win-arm64/native/WebView2Loader.dll",
    "lib/runtimes/win-x86/native/WebView2Loader.dll",
])
