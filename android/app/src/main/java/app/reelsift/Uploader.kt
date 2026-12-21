package app.reelsift

import android.content.ContentResolver
import android.content.ContentUris
import android.net.Uri
import android.os.Build
import android.provider.MediaStore
import android.provider.OpenableColumns
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

/** One photo or video on this phone, and where it goes under the computer's import folder. */
data class Item(val uri: Uri, val rel: String, val size: Long, val mtimeMs: Long)

/**
 * Sends photos and videos from this phone to your computer over your own Wi-Fi. Each file lands in the computer's
 * import folder (one folder for this phone, the phone's own folder layout below it), so the next scan picks it up.
 * Files already there are skipped. Nothing on the phone is changed or deleted.
 */
class Uploader(private val server: Server, private val cr: ContentResolver, private val device: String) {

    /** Every photo and video in the phone's media library. */
    fun everything(): List<Item> {
        val out = ArrayList<Item>()
        for (base in listOf(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, MediaStore.Video.Media.EXTERNAL_CONTENT_URI)) {
            val cols = mutableListOf(MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME, MediaStore.MediaColumns.SIZE,
                MediaStore.MediaColumns.DATE_MODIFIED, MediaStore.MediaColumns.DATE_TAKEN)
            cols += if (Build.VERSION.SDK_INT >= 29) MediaStore.MediaColumns.RELATIVE_PATH else @Suppress("DEPRECATION") MediaStore.MediaColumns.DATA
            cr.query(base, cols.toTypedArray(), null, null, null)?.use { c ->
                while (c.moveToNext()) {
                    val id = c.getLong(0); val name = c.getString(1) ?: continue; val size = c.getLong(2)
                    val taken = c.getLong(4).takeIf { it > 0 } ?: (c.getLong(3) * 1000)
                    val folder = Link.mediaFolder(c.getString(5))
                    if (size <= 0) continue
                    var uri = ContentUris.withAppendedId(base, id)
                    if (Build.VERSION.SDK_INT >= 29) runCatching { uri = MediaStore.setRequireOriginal(uri) }   // keep GPS in photos
                    out += Item(uri, folder + name, size, taken)
                }
            }
        }
        return out
    }

    /** Files picked by hand (the system picker, or shared from another app). */
    fun picked(uris: List<Uri>): List<Item> = uris.mapNotNull { u ->
        cr.query(u, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
            if (!c.moveToFirst()) null else {
                val name = c.getString(0) ?: "file"; val size = c.getLong(1)
                if (size <= 0) null else Item(u, "Uploads/$name", size, System.currentTimeMillis())
            }
        }
    }

    private fun open(path: String, method: String): HttpURLConnection =
        (URL("http://${server.host}:${server.port}$path").openConnection() as HttpURLConnection).apply {
            requestMethod = method; connectTimeout = 8000; readTimeout = 120000
            setRequestProperty("Cookie", "rk=${server.key}")
        }

    /** The phone folders the computer takes on their own (its [devices] phone_folders). Never Documents or Music. */
    fun folders(): List<String> {
        val body = JSONObject().put("device", device).put("files", JSONArray()).toString().toByteArray()
        val con = open("/api/upload/have", "POST")
        con.doOutput = true; con.setRequestProperty("Content-Type", "application/json"); con.setFixedLengthStreamingMode(body.size)
        con.outputStream.use { it.write(body) }
        if (con.responseCode != 200) throw IllegalStateException("computer said ${con.responseCode}")
        val arr = JSONObject(con.inputStream.bufferedReader().readText()).optJSONArray("folders") ?: JSONArray()
        return (0 until arr.length()).map { arr.getString(it) }
    }

    /** Which of these the computer does not have yet. */
    fun needed(items: List<Item>): List<Item> {
        val need = HashSet<String>()
        for (chunk in items.chunked(500)) {
            val files = JSONArray(); chunk.forEach { files.put(JSONObject().put("rel", it.rel).put("size", it.size)) }
            val body = JSONObject().put("device", device).put("files", files).toString().toByteArray()
            val con = open("/api/upload/have", "POST")
            con.doOutput = true; con.setRequestProperty("Content-Type", "application/json"); con.setFixedLengthStreamingMode(body.size)
            con.outputStream.use { it.write(body) }
            if (con.responseCode != 200) throw IllegalStateException("computer said ${con.responseCode}")
            val arr = JSONObject(con.inputStream.bufferedReader().readText()).getJSONArray("need")
            for (i in 0 until arr.length()) need += arr.getString(i)
        }
        return items.filter { it.rel in need }
    }

    /** Send one file. progress(bytesSoFar) is called as it goes. */
    fun send(item: Item, cancelled: () -> Boolean, progress: (Long) -> Unit) {
        val q = "device=" + enc(device) + "&rel=" + enc(item.rel) + "&mtime=" + item.mtimeMs
        val con = open("/api/upload?$q", "PUT")
        con.doOutput = true; con.setFixedLengthStreamingMode(item.size)
        con.setRequestProperty("Content-Type", "application/octet-stream")
        cr.openInputStream(item.uri)?.use { input ->
            con.outputStream.use { out ->
                val buf = ByteArray(1 shl 16); var sent = 0L
                while (sent < item.size) {
                    if (cancelled()) { con.disconnect(); throw InterruptedException() }
                    val n = input.read(buf, 0, minOf(buf.size.toLong(), item.size - sent).toInt())
                    if (n < 0) break
                    out.write(buf, 0, n); sent += n; progress(sent)
                }
                if (sent != item.size) throw IllegalStateException("the file changed while sending")
            }
        } ?: throw IllegalStateException("could not open ${item.rel}")
        if (con.responseCode != 200) throw IllegalStateException("computer said ${con.responseCode}")
    }

    private fun enc(s: String) = URLEncoder.encode(s, "UTF-8")
}
