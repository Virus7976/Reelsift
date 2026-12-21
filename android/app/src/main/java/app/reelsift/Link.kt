package app.reelsift

import java.net.URI

/** One computer running `reelsift review --phone`. */
data class Server(val host: String, val port: Int, val key: String) {
    val base: String get() = "http://${hostForUrl()}:$port"
    /** The page, with the key once: the computer answers with a cookie, so later requests need no key. */
    val url: String get() = "$base/?k=$key"
    private fun hostForUrl() = if (host.contains(':') && !host.startsWith("[")) "[$host]" else host
}

object Link {
    const val DEFAULT_PORT = 8770

    /**
     * Understands what people actually paste or type:
     *  - the full link the computer prints:  http://192.168.1.20:8770/?k=AbC123
     *  - an app link:                         reelsift://connect?url=<that link>
     *  - an address plus the key typed apart: "192.168.1.20" or "192.168.1.20:8771" with key "AbC123"
     */
    fun parse(input: String, typedKey: String = ""): Server? {
        val text = input.trim()
        val key = typedKey.trim()
        if (text.isEmpty()) return null
        if (text.startsWith("reelsift://", ignoreCase = true)) {
            val inner = query(URI(text).rawQuery)["url"] ?: return null
            return parse(java.net.URLDecoder.decode(inner, "UTF-8"), key)
        }
        val withScheme = if (text.contains("://")) text else "http://$text"
        val uri = try { URI(withScheme) } catch (e: Exception) { return null }
        val host = uri.host ?: return null
        if (!uri.scheme.equals("http", ignoreCase = true)) return null
        val port = if (uri.port > 0) uri.port else DEFAULT_PORT
        val k = query(uri.rawQuery)["k"] ?: key
        if (k.isEmpty() || !k.matches(Regex("[A-Za-z0-9_\\-]{6,64}"))) return null
        return Server(host.trim('[', ']'), port, k)
    }

    fun query(raw: String?): Map<String, String> =
        (raw ?: "").split('&').mapNotNull {
            val i = it.indexOf('=')
            if (i <= 0) null else it.substring(0, i) to it.substring(i + 1)
        }.toMap()

    /** Every other address in the phone's own /24 network: where the computer will be on a home Wi-Fi. */
    fun neighbours(phoneIp: String): List<String> {
        val p = phoneIp.split('.')
        if (p.size != 4 || p.any { it.toIntOrNull() == null }) return emptyList()
        val prefix = p.take(3).joinToString(".")
        return (1..254).map { "$prefix.$it" }.filter { it != phoneIp }
    }

    /** The answer to /api/hello, without a JSON library: {"app": "reelsift", "version": "1.0.0", "name": "DESKTOP-1"}. */
    fun hello(json: String): Pair<String, String>? {
        fun field(name: String) = Regex("\"$name\"\\s*:\\s*\"([^\"]*)\"").find(json)?.groupValues?.get(1)
        if (field("app") != "reelsift") return null
        return (field("name") ?: "") to (field("version") ?: "")
    }

    /**
     * The folder a phone file sits in, as a path ending in "/": "DCIM/Camera/" from MediaStore's
     * RELATIVE_PATH, or from an old full path like "/storage/emulated/0/DCIM/Camera/x.jpg".
     */
    fun mediaFolder(raw: String?): String {
        var p = (raw ?: "").replace('\\', '/')
        if (p.startsWith("/")) {
            p = p.substringBeforeLast('/', "")
            p = Regex("^/storage/(emulated/\\d+|[^/]+)/?").replace(p, "").let { if (it.startsWith("/")) it.drop(1) else it }
        }
        p = p.split('/').filter { it.isNotEmpty() && it != "." && it != ".." }.joinToString("/")
        return if (p.isEmpty()) "" else "$p/"
    }

    /** True when [rel] ("DCIM/Camera/a.jpg") sits in one of [folders] ("DCIM", "Android/media/x"), any case. */
    fun inFolders(rel: String, folders: List<String>): Boolean {
        val r = rel.trim('/').lowercase()
        return folders.map { it.trim('/').lowercase() }.any { it.isNotEmpty() && (r == it || r.startsWith("$it/")) }
    }
}
