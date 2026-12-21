# The page talks to the app only through the WebView itself; nothing is called by name.
-keepattributes SourceFile,LineNumberTable

# The review page calls the app through window.ReelsiftApp (MainActivity.Bridge).
-keepclassmembers class app.reelsift.MainActivity$Bridge { @android.webkit.JavascriptInterface <methods>; }
