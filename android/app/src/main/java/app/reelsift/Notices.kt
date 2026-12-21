package app.reelsift

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build

/**
 * One quiet notification per job (like obsi-core's WorkNotice): live progress, then done or failed.
 * A job that follows another gets its own tag, so a notice that times out never takes the new one with it.
 */
object Notices {
    const val UPLOAD = "upload"
    const val UPDATE = "update"
    const val UPLOAD_ID = 1
    private const val CHANNEL = "work"

    fun manager(ctx: Context): NotificationManager {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "Uploads and updates", NotificationManager.IMPORTANCE_LOW).apply {
                description = "Progress while files go to your computer or an update downloads."
                setShowBadge(false)
            })
        }
        return nm
    }

    private fun open(ctx: Context): PendingIntent = PendingIntent.getActivity(
        ctx, 0, Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP), PendingIntent.FLAG_IMMUTABLE,
    )

    fun builder(ctx: Context): Notification.Builder {
        manager(ctx)
        @Suppress("DEPRECATION")
        val b = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(ctx, CHANNEL) else Notification.Builder(ctx)
        return b.setSmallIcon(R.drawable.ic_notice).setContentIntent(open(ctx)).setOnlyAlertOnce(true)
    }

    fun progressNotice(ctx: Context, title: String, text: String, done: Long, total: Long): Notification =
        builder(ctx).setContentTitle(title).setContentText(text).setOngoing(true)
            .setProgress(1000, if (total > 0) (done * 1000 / total).toInt() else 0, total <= 0).build()

    fun progress(ctx: Context, tag: String, title: String, text: String, done: Long, total: Long) {
        runCatching { manager(ctx).notify(tag, 0, progressNotice(ctx, title, text, done, total)) }
    }

    fun done(ctx: Context, tag: String, title: String, text: String) {
        runCatching { manager(ctx).notify(tag + "-done", 0, builder(ctx).setContentTitle(title).setContentText(text).setAutoCancel(true).build()) }
        cancel(ctx, tag)
    }

    fun tap(ctx: Context, tag: String, title: String, text: String, tap: PendingIntent) {
        runCatching { manager(ctx).notify(tag, 0, builder(ctx).setContentTitle(title).setContentText(text).setContentIntent(tap).setAutoCancel(true).build()) }
    }

    fun cancel(ctx: Context, tag: String) = runCatching { manager(ctx).cancel(tag, 0) }
}
