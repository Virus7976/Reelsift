package app.reelsift

import android.app.Service
import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.provider.Settings
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

sealed interface UploadState {
    data object Idle : UploadState
    data object Looking : UploadState
    data class Sending(val file: Int, val files: Int, val name: String, val bytes: Long, val total: Long, val skipped: Int) : UploadState
    data class Finished(val sent: Int, val failed: Int, val skipped: Int, val stopped: Boolean, val problem: String? = null) : UploadState
}

/**
 * Sends files to your computer as a foreground job, so it keeps going with the screen off or the app
 * closed. A notification shows the progress and the result. Nothing on the phone is changed or deleted.
 */
class UploadService : Service() {
    companion object {
        private val _state = MutableStateFlow<UploadState>(UploadState.Idle)
        val state: StateFlow<UploadState> = _state.asStateFlow()
        @Volatile private var stopAsked = false

        /** Send every photo and video that is new to the computer. */
        fun sendAll(ctx: Context) = start(ctx, null)

        /** Send these files (picked, or shared from another app). */
        fun send(ctx: Context, uris: List<Uri>) = start(ctx, uris)

        fun stop() { stopAsked = true }

        val busy: Boolean get() = _state.value is UploadState.Looking || _state.value is UploadState.Sending

        private fun start(ctx: Context, uris: List<Uri>?) {
            if (busy) return
            val i = Intent(ctx, UploadService::class.java).putExtra("all", uris == null)
            if (!uris.isNullOrEmpty()) {
                // The read grant goes with the intent, so the service may read files shared to the app.
                val clip = ClipData.newRawUri("files", uris[0])
                uris.drop(1).forEach { clip.addItem(ClipData.Item(it)) }
                i.clipData = clip
                i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            _state.value = UploadState.Looking
            ctx.startForegroundService(i)
        }

        fun deviceName(ctx: Context): String =
            (Settings.Global.getString(ctx.contentResolver, "device_name")?.takeIf { it.isNotBlank() } ?: Build.MODEL ?: "Phone").trim()
    }

    private var worker: Thread? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val n = Notices.progressNotice(this, "Sending to your computer", "Looking at what it already has…", 0, 0)
        if (Build.VERSION.SDK_INT >= 29) startForeground(Notices.UPLOAD_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        else startForeground(Notices.UPLOAD_ID, n)
        if (worker?.isAlive == true) return START_NOT_STICKY
        val all = intent?.getBooleanExtra("all", true) ?: true
        val uris = intent?.clipData?.let { c -> (0 until c.itemCount).map { c.getItemAt(it).uri } }.orEmpty()
        val server = Prefs.server(this)
        if (server == null) { finish(UploadState.Finished(0, 0, 0, false, "No computer is set up.")); return START_NOT_STICKY }
        stopAsked = false
        worker = Thread { run(server, all, uris) }.apply { start() }
        return START_NOT_STICKY
    }

    private fun run(server: Server, all: Boolean, uris: List<Uri>) {
        // Keep the Wi-Fi and the CPU awake while sending; the screen may go off.
        @Suppress("DEPRECATION")
        val wifi = (applicationContext.getSystemService(WIFI_SERVICE) as WifiManager)
            .createWifiLock(if (Build.VERSION.SDK_INT >= 29) WifiManager.WIFI_MODE_FULL_LOW_LATENCY else WifiManager.WIFI_MODE_FULL_HIGH_PERF, "reelsift:upload")
        val cpu = (getSystemService(POWER_SERVICE) as PowerManager).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "reelsift:upload")
        runCatching { wifi.acquire(); cpu.acquire(6 * 3600_000L) }
        var sent = 0; var failed = 0; var skipped = 0
        val result = runCatching {
            val up = Uploader(server, contentResolver, deviceName(this))
            // Everything new: only the folders the computer takes (DCIM, Pictures...), never Documents or Music,
            // where notes apps keep their attachments. Picked and shared files are yours to send.
            val offered = if (all) up.folders().let { f -> up.everything().filter { Link.inFolders(it.rel, f) } } else up.picked(uris)
            val todo = up.needed(offered)
            skipped = offered.size - todo.size
            val total = todo.sumOf { it.size }.coerceAtLeast(1)
            var before = 0L; var lastShown = 0L
            for ((i, item) in todo.withIndex()) {
                if (stopAsked) break
                val name = item.rel.substringAfterLast('/')
                val ok = runCatching {
                    up.send(item, { stopAsked }) { n ->
                        val now = System.currentTimeMillis()
                        if (now - lastShown > 250 || n == item.size) {
                            lastShown = now
                            val s = UploadState.Sending(i + 1, todo.size, name, before + n, total, skipped)
                            _state.value = s
                            Notices.manager(this).notify(Notices.UPLOAD_ID, Notices.progressNotice(this,
                                "Sending ${i + 1} of ${todo.size} to your computer", "${human(before + n)} of ${human(total)}", before + n, total))
                        }
                    }
                }
                if (ok.isSuccess) sent++ else if (ok.exceptionOrNull() !is InterruptedException) failed++
                before += item.size
            }
        }
        runCatching { if (wifi.isHeld) wifi.release(); if (cpu.isHeld) cpu.release() }
        finish(UploadState.Finished(sent, failed, skipped, stopAsked, result.exceptionOrNull()?.let {
            "Could not reach your computer (${it.message ?: it.javaClass.simpleName}). Is reelsift review --phone running?"
        }))
    }

    private fun finish(s: UploadState.Finished) {
        _state.value = s
        stopForeground(STOP_FOREGROUND_REMOVE)
        Notices.done(this, Notices.UPLOAD, summary(s).first, summary(s).second)
        stopSelf()
    }
}

/** A title and a line for a finished upload, for the screen and the notification. */
fun summary(s: UploadState.Finished): Pair<String, String> = when {
    s.problem != null -> "Not sent" to s.problem
    s.stopped -> "Stopped" to "${s.sent} sent before you stopped."
    s.sent == 0 && s.failed == 0 -> "Nothing new to send" to "Your computer already has all ${s.skipped}."
    else -> "${s.sent} sent to your computer" to buildString {
        if (s.failed > 0) append("${s.failed} could not be sent. Send again to retry them. ")
        if (s.skipped > 0) append("${s.skipped} were already there.")
    }.trim()
}

fun human(b: Long): String = when {
    b >= 1L shl 30 -> "%.1f GB".format(b / (1L shl 30).toDouble())
    b >= 1L shl 20 -> "%.0f MB".format(b / (1L shl 20).toDouble())
    else -> "${b / 1024} KB"
}

/** The computer this phone talks to. */
object Prefs {
    private fun p(ctx: Context) = ctx.getSharedPreferences("reelsift", Context.MODE_PRIVATE)
    fun server(ctx: Context): Server? {
        val host = p(ctx).getString("host", null) ?: return null
        return Server(host, p(ctx).getInt("port", Link.DEFAULT_PORT), p(ctx).getString("key", "") ?: "")
    }
    fun save(ctx: Context, s: Server) = p(ctx).edit().putString("host", s.host).putInt("port", s.port).putString("key", s.key).apply()
    fun computerName(ctx: Context): String = p(ctx).getString("name", "") ?: ""
    fun saveName(ctx: Context, name: String) = p(ctx).edit().putString("name", name).apply()
    fun appearance(ctx: Context): String = p(ctx).getString("appearance", "auto") ?: "auto"
    fun saveAppearance(ctx: Context, v: String) = p(ctx).edit().putString("appearance", v).apply()
}
