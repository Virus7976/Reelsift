package app.reelsift.update

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.ProcessLifecycleOwner
import app.reelsift.BuildConfig
import app.reelsift.Notices
import app.reelsift.ReelsiftApp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL

data class UpdateInfo(val version: String, val notes: String, val url: String, val size: Long, val assetName: String)

sealed interface UpdateState {
    data object Idle : UpdateState
    data object Checking : UpdateState
    data object UpToDate : UpdateState
    /** [skipped]: you tapped Not now. No pop-up for a day, but Settings still shows it. */
    data class Available(val info: UpdateInfo, val skipped: Boolean = false) : UpdateState
    data class Downloading(val info: UpdateInfo, val done: Long, val total: Long) : UpdateState
    data class Ready(val info: UpdateInfo, val file: File) : UpdateState
    data class Installing(val info: UpdateInfo) : UpdateState
    data class Failed(val message: String) : UpdateState
}

/**
 * Updates the app from its own GitHub releases, the way the Obsi apps do (obsi-core update/SelfUpdate.kt):
 * it reads the latest release, downloads the APK inside the app with live progress, and hands it to
 * Android's package installer. On Android 14 and up the OK is asked first, so it is one tap.
 */
class SelfUpdate(private val context: Context) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val _state = MutableStateFlow<UpdateState>(UpdateState.Idle)
    val state: StateFlow<UpdateState> = _state.asStateFlow()
    private val prefs = context.getSharedPreferences("reelsift-update", Context.MODE_PRIVATE)

    val currentVersion: String get() = BuildConfig.VERSION_NAME

    var autoCheck: Boolean
        get() = prefs.getBoolean("autoCheck", true)
        set(v) { prefs.edit().putBoolean("autoCheck", v).apply() }

    private val snoozeMs = 24 * 3600_000L

    fun isSnoozed(version: String): Boolean =
        version == prefs.getString("ignored", "") && System.currentTimeMillis() - prefs.getLong("snoozedAt", 0L) < snoozeMs

    fun onAppFront() {
        resumeWaiting()
        if (autoCheck && System.currentTimeMillis() - prefs.getLong("lastCheck", 0L) > 12 * 3600_000L) check()
    }

    fun check() {
        val s = _state.value
        if (s is UpdateState.Checking || s is UpdateState.Downloading || s is UpdateState.Installing) return
        _state.value = UpdateState.Checking
        scope.launch {
            val r = runCatching { fetch("https://api.github.com/repos/${BuildConfig.UPDATE_REPO}/releases/latest") }
            prefs.edit().putLong("lastCheck", System.currentTimeMillis()).apply()
            val info = r.getOrNull()
            _state.value = when {
                r.isFailure -> UpdateState.Failed(r.exceptionOrNull()?.message ?: "Could not reach GitHub.")
                info != null && newer(info.version, currentVersion) -> UpdateState.Available(info, isSnoozed(info.version))
                else -> UpdateState.UpToDate
            }
        }
    }

    private fun fetch(url: String): UpdateInfo? {
        val c = URL(url).openConnection() as HttpURLConnection
        c.connectTimeout = 15000; c.readTimeout = 30000
        c.setRequestProperty("Accept", "application/vnd.github+json")
        try {
            if (c.responseCode == 404) return null   // no release yet
            if (c.responseCode != 200) error("GitHub answered ${c.responseCode}.")
            return parse(JSONObject(c.inputStream.bufferedReader().readText()))
        } finally { c.disconnect() }
    }

    companion object {
        /** A GitHub release: its tag (vX.Y.Z), notes, and the first .apk asset. */
        fun parse(o: JSONObject): UpdateInfo? {
            val tag = o.optString("tag_name").ifEmpty { return null }
            val assets = o.optJSONArray("assets") ?: return null
            for (i in 0 until assets.length()) {
                val a = assets.getJSONObject(i)
                val name = a.optString("name")
                if (name.endsWith(".apk", true)) {
                    return UpdateInfo(tag.removePrefix("v"), o.optString("body"), a.optString("browser_download_url"), a.optLong("size"), name)
                }
            }
            return null
        }

        fun newer(a: String, b: String): Boolean {
            fun parts(v: String) = v.removePrefix("v").split('.', '-').map { it.takeWhile(Char::isDigit).toIntOrNull() ?: 0 }
            val x = parts(a); val y = parts(b)
            for (i in 0 until maxOf(x.size, y.size)) {
                val d = x.getOrElse(i) { 0 } - y.getOrElse(i) { 0 }
                if (d != 0) return d > 0
            }
            return false
        }

        fun alreadyDownloaded(fileLength: Long, size: Long): Boolean = size > 0 && fileLength == size
    }

    /** "Not now": no pop-up for this version for a day. It stays in Settings, ready to install. */
    fun ignore(info: UpdateInfo) {
        prefs.edit().putString("ignored", info.version).putLong("snoozedAt", System.currentTimeMillis()).apply()
        _state.value = UpdateState.Available(info, skipped = true)
    }

    private var downloadJob: Job? = null

    private fun download(info: UpdateInfo) {
        if (_state.value is UpdateState.Downloading) return
        _state.value = UpdateState.Downloading(info, 0, info.size)
        downloadJob = scope.launch {
            runCatching {
                val dir = File(context.cacheDir, "updates").apply { mkdirs() }
                val file = File(dir, "reelsift-${info.version}.apk")
                // Only this version's file stays. A whole one from a cancelled install is used again.
                dir.listFiles()?.forEach { if (it.name != file.name) it.deleteRecursively() }
                if (alreadyDownloaded(file.length(), info.size)) return@runCatching file
                val c = URL(info.url).openConnection() as HttpURLConnection
                c.connectTimeout = 15000; c.readTimeout = 30000; c.instanceFollowRedirects = true
                try {
                    if (c.responseCode != 200) error("Download answered ${c.responseCode}.")
                    val total = c.contentLengthLong.takeIf { it > 0 } ?: info.size
                    var done = 0L; var last = 0L
                    file.outputStream().use { out ->
                        c.inputStream.use { input ->
                            val buf = ByteArray(64 * 1024)
                            while (true) {
                                if (!isActive) throw kotlinx.coroutines.CancellationException("Stopped")
                                val n = input.read(buf)
                                if (n < 0) break
                                out.write(buf, 0, n); done += n
                                val now = System.currentTimeMillis()
                                if (now - last > 120) {
                                    last = now
                                    _state.value = UpdateState.Downloading(info, done, total)
                                    Notices.progress(context, Notices.UPDATE, "Downloading Reelsift ${info.version}", "${done / 1_000_000} of ${total / 1_000_000} MB", done, total)
                                }
                            }
                        }
                    }
                    if (total > 0 && done != total) error("The download stopped early. Try again.")
                } finally { c.disconnect() }
                file
            }.onSuccess {
                val ready = UpdateState.Ready(info, it)
                _state.value = ready
                Notices.cancel(context, Notices.UPDATE)
                if (installWhenDone) { installWhenDone = false; downloaded = ready; finishInstall() }
            }.onFailure {
                if (it is kotlinx.coroutines.CancellationException) return@onFailure
                _state.value = UpdateState.Failed(it.message ?: "Download failed.")
                Notices.done(context, Notices.UPDATE, "Update not downloaded", it.message ?: "Download failed.")
            }
        }
    }

    fun canInstall(): Boolean = context.packageManager.canRequestPackageInstalls()

    /** Opens the Android screen where you allow installs from this app. */
    private fun askPermission() {
        context.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${context.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    private var sessionId = -1
    private var approved = false
    private var downloaded: UpdateState.Ready? = null
    private var installWhenDone = false
    private var waitingFor: UpdateInfo? = null
    private var pendingConfirm: Intent? = null

    private fun newSession(): Int {
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
        params.setAppPackageName(context.packageName)
        if (Build.VERSION.SDK_INT >= 31) params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        return context.packageManager.packageInstaller.createSession(params)
    }

    private fun resultIntent(id: Int) = PendingIntent.getBroadcast(
        context, id, Intent(context, InstallReceiver::class.java).setPackage(context.packageName),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE,
    )

    private fun resumeWaiting() {
        pendingConfirm?.let { pendingConfirm = null; showConfirm(it) }
        if (!canInstall()) return
        waitingFor?.let { waitingFor = null; installFlow(it) }
    }

    /** The Install button: approval first (Android 14 and up), then download, then install. */
    fun installFlow(info: UpdateInfo) {
        if (!canInstall()) { waitingFor = info; askPermission(); return }
        waitingFor = null
        sessionId = -1; approved = false; downloaded = null; installWhenDone = true
        if (Build.VERSION.SDK_INT >= 34) runCatching {
            val id = newSession()
            context.packageManager.packageInstaller.openSession(id).use { s ->
                s.requestUserPreapproval(
                    PackageInstaller.PreapprovalDetails.Builder().setPackageName(context.packageName).setLabel("Reelsift")
                        .setLocale(android.icu.util.ULocale.getDefault()).build(),
                    resultIntent(id).intentSender,
                )
            }
            sessionId = id
        }
        download(info)
    }

    internal fun onPreapproved() { approved = true; finishInstall() }

    private fun finishInstall() {
        val ready = downloaded ?: return
        _state.value = UpdateState.Installing(ready.info)
        if (sessionId >= 0 && !approved) return   // waiting for the OK; onPreapproved() comes back here
        scope.launch {
            runCatching {
                val pi = context.packageManager.packageInstaller
                val id = if (sessionId >= 0) sessionId else newSession()
                sessionId = -1
                pi.openSession(id).use { session ->
                    ready.file.inputStream().use { input ->
                        session.openWrite("reelsift.apk", 0, ready.file.length()).use { out -> input.copyTo(out); session.fsync(out) }
                    }
                    session.commit(resultIntent(id).intentSender)
                }
            }.onFailure { _state.value = UpdateState.Failed(it.message ?: "Could not start the install.") }
        }
    }

    /** Shows Android's install prompt when the app is in front; otherwise a notice that opens it. */
    internal fun confirmNeeded(confirm: Intent) {
        val front = ProcessLifecycleOwner.get().lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)
        if (front && showConfirm(confirm)) return
        pendingConfirm = confirm
        val tap = PendingIntent.getActivity(context, 7401, confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        Notices.tap(context, Notices.UPDATE, "Tap to install Reelsift", "The update is downloaded.", tap)
    }

    private fun showConfirm(confirm: Intent): Boolean = runCatching {
        context.startActivity(confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); Notices.cancel(context, Notices.UPDATE)
    }.isSuccess

    /** The install stopped. A turned-down OK (Android 14 and up) also stops its download. */
    internal fun installFailed(message: String, preApproval: Boolean) {
        if (preApproval || (sessionId >= 0 && !approved)) {
            val id = sessionId
            sessionId = -1; approved = false; installWhenDone = false; downloaded = null
            runCatching { if (id >= 0) context.packageManager.packageInstaller.abandonSession(id) }
            val info = when (val s = _state.value) {
                is UpdateState.Downloading -> s.info
                is UpdateState.Installing -> s.info
                is UpdateState.Ready -> s.info
                else -> null
            }
            downloadJob?.cancel(); downloadJob = null
            Notices.cancel(context, Notices.UPDATE)
            _state.value = if (info != null) UpdateState.Available(info, isSnoozed(info.version)) else UpdateState.Failed(message)
            return
        }
        pendingConfirm = null
        _state.value = UpdateState.Failed(message)
    }

    init {
        // Each time the app comes to the front: look for an update when one is due, and carry on with an
        // install that was waiting (for Android's "allow installs" page, or for a tap on its prompt).
        ProcessLifecycleOwner.get().lifecycle.addObserver(object : DefaultLifecycleObserver {
            override fun onStart(owner: LifecycleOwner) = onAppFront()
        })
    }
}

class InstallReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val updates = (context.applicationContext as? ReelsiftApp)?.updates ?: return
        val pre = intent.getBooleanExtra("android.content.pm.extra.PRE_APPROVAL", false)
        when (intent.getIntExtra(PackageInstaller.EXTRA_STATUS, -1)) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                @Suppress("DEPRECATION")
                val confirm = if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java) else intent.getParcelableExtra(Intent.EXTRA_INTENT)
                confirm?.let { updates.confirmNeeded(it) }
            }
            PackageInstaller.STATUS_SUCCESS -> if (pre) updates.onPreapproved()
            else -> updates.installFailed(intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE) ?: "The install did not finish.", pre)
        }
    }
}
