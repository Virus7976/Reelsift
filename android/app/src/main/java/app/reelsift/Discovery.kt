package app.reelsift

import java.net.HttpURLConnection
import java.net.Inet4Address
import java.net.NetworkInterface
import java.net.URL
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/** A computer that answered on the network. */
data class Found(val host: String, val port: Int, val name: String, val version: String)

/** Finds computers running Reelsift on the same Wi-Fi by asking each neighbour once, in parallel. */
object Discovery {
    fun phoneIps(): List<String> = try {
        NetworkInterface.getNetworkInterfaces().toList()
            .filter { it.isUp && !it.isLoopback }
            .flatMap { it.inetAddresses.toList() }
            .filterIsInstance<Inet4Address>()
            .filter { it.isSiteLocalAddress }
            .map { it.hostAddress ?: "" }
            .filter { it.isNotEmpty() }
    } catch (e: Exception) {
        emptyList()
    }

    fun hello(host: String, port: Int, timeoutMs: Int = 600): Found? = try {
        val c = URL("http://$host:$port/api/hello").openConnection() as HttpURLConnection
        c.connectTimeout = timeoutMs; c.readTimeout = timeoutMs
        try {
            if (c.responseCode != 200) null
            else Link.hello(c.inputStream.bufferedReader().readText())?.let { (name, v) -> Found(host, port, name, v) }
        } finally {
            c.disconnect()
        }
    } catch (e: Exception) {
        null
    }

    /** Blocking; call it off the main thread. Takes about two seconds on a home network. */
    fun scan(port: Int = Link.DEFAULT_PORT): List<Found> {
        val hosts = phoneIps().flatMap { Link.neighbours(it) }.distinct()
        if (hosts.isEmpty()) return emptyList()
        val pool = Executors.newFixedThreadPool(64)
        val jobs = hosts.map { h -> pool.submit<Found?> { hello(h, port) } }
        pool.shutdown()
        pool.awaitTermination(15, TimeUnit.SECONDS)
        return jobs.mapNotNull { runCatching { it.get(0, TimeUnit.SECONDS) }.getOrNull() }
    }
}
