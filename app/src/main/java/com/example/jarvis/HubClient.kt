package com.example.jarvis

import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.MessageDigest

data class HubDevice(val id: String, val name: String, val type: String, val online: Boolean)

/** A file announced by another device (file.offer). */
data class FileMeta(val fileId: String, val name: String, val size: Long, val sha256: String) {
    fun toJson(): JSONObject = JSONObject().put("file_id", fileId).put("name", name).put("size", size).put("sha256", sha256)

    companion object {
        fun from(o: JSONObject): FileMeta? {
            val id = o.optString("file_id")
            if (!id.matches(Regex("[a-f0-9]{8,64}"))) return null
            val size = o.optLong("size", -1)
            val sha = o.optString("sha256")
            if (size < 0 || sha.length != 64) return null
            val name = File(o.optString("name", "file").replace('\u0000', ' ')).name.trim().trimStart('.').ifBlank { "file" }
            return FileMeta(id, name, size, sha)
        }
    }
}

/**
 * Talks to the JARVIS Hub (hub/hub_server.py): a live Server-Sent-Events stream for incoming messages, signed
 * messages out, and file upload/download. Only java.net + org.json + the pure-Kotlin [HubCrypto].
 * All methods that touch the network are blocking: call them from a background thread.
 */
class HubClient(
    baseUrl: String,
    hubKey: String,
    val deviceId: String,
    private val deviceName: String,
    private val deviceType: String = "phone",
    private val listener: Listener,
) {
    interface Listener {
        /** Called on a background thread. Only signed, fresh, non-replayed messages get here. */
        fun onMessage(from: String, type: String, body: JSONObject, envelopeId: String)
        fun onConnection(connected: Boolean)
    }

    private val base = baseUrl.trim().trimEnd('/')
    private val keys = HubKeys(hubKey)
    private val verifier = HubCrypto.Verifier(keys)

    @Volatile var connected = false
        private set
    @Volatile private var stopped = false
    private var thread: Thread? = null
    @Volatile private var stream: HttpURLConnection? = null

    private fun open(method: String, path: String, timeoutMs: Int = 20_000): HttpURLConnection {
        val c = URL(base + path).openConnection() as HttpURLConnection
        c.requestMethod = method
        c.connectTimeout = 15_000
        c.readTimeout = timeoutMs
        c.setRequestProperty("X-Jarvis-Auth", keys.auth)
        return c
    }

    // ---------------------------------------------------------------- live stream

    fun start() {
        if (thread != null) return
        stopped = false
        thread = Thread({ loop() }, "jarvis-hub").also { it.isDaemon = true; it.start() }
    }

    fun stop() {
        stopped = true
        try { stream?.disconnect() } catch (_: Exception) {}
        thread?.interrupt()
        thread = null
    }

    private fun loop() {
        var backoff = 1_000L
        while (!stopped) {
            try {
                val q = "device=" + enc(deviceId) + "&name=" + enc(deviceName) + "&type=" + enc(deviceType)
                val c = open("GET", "/v1/stream?$q", timeoutMs = 75_000)
                stream = c
                if (c.responseCode == 200) {
                    setConnected(true)
                    backoff = 1_000L
                    val data = StringBuilder()
                    c.inputStream.bufferedReader(Charsets.UTF_8).use { r ->
                        while (!stopped) {
                            val line = r.readLine() ?: break
                            if (line.startsWith("data: ")) {
                                if (data.isNotEmpty()) data.append('\n')
                                data.append(line.substring(6))
                            } else if (line.isEmpty() && data.isNotEmpty()) {
                                val payload = data.toString()
                                data.setLength(0)
                                dispatch(payload)
                            }
                        }
                    }
                }
                try { c.disconnect() } catch (_: Exception) {}
            } catch (_: Exception) {
            }
            setConnected(false)
            if (stopped) break
            try { Thread.sleep(backoff) } catch (_: InterruptedException) { break }
            backoff = minOf(backoff * 2, 30_000L)
        }
    }

    private fun setConnected(v: Boolean) {
        if (connected == v) return
        if (stopped && !v) { connected = false; return }
        connected = v
        try { listener.onConnection(v) } catch (_: Exception) {}
    }

    private fun dispatch(payload: String) {
        try {
            val o = JSONObject(payload)
            val env = Envelope(
                o.getString("id"), o.getString("from"), o.getString("to"), o.getLong("ts"),
                o.getString("type"), o.getString("body"), o.getString("sig"),
            )
            if (env.to != deviceId || env.from == deviceId) return
            if (!verifier.accept(env)) return
            listener.onMessage(env.from, env.type, JSONObject(env.body), env.id)
        } catch (_: Exception) {
            // Malformed or hostile message: ignore, keep the stream alive.
        }
    }

    // ---------------------------------------------------------------- requests

    fun devices(): List<HubDevice> {
        val c = open("GET", "/v1/devices")
        try {
            if (c.responseCode != 200) throw java.io.IOException("hub said ${c.responseCode}")
            val arr: JSONArray = JSONObject(c.inputStream.bufferedReader().use { it.readText() }).getJSONArray("devices")
            return (0 until arr.length()).map {
                val d = arr.getJSONObject(it)
                HubDevice(d.getString("id"), d.optString("name", "device"), d.optString("type", ""), d.optBoolean("online", false))
            }.filter { it.id != deviceId }
        } finally {
            c.disconnect()
        }
    }

    /** Signs and sends. Throws NoSuchElementException when the hub does not know the target device. */
    fun send(to: String, type: String, body: JSONObject) {
        val e = HubCrypto.make(keys, deviceId, to, type, body.toString())
        val json = JSONObject()
            .put("id", e.id).put("from", e.from).put("to", e.to).put("ts", e.ts)
            .put("type", e.type).put("body", e.body).put("sig", e.sig)
        val c = open("POST", "/v1/send")
        try {
            c.doOutput = true
            c.setRequestProperty("Content-Type", "application/json")
            c.outputStream.use { it.write(json.toString().toByteArray(Charsets.UTF_8)) }
            when (val code = c.responseCode) {
                200 -> {}
                404 -> throw NoSuchElementException("that device is unknown to the hub")
                else -> throw java.io.IOException("hub said $code")
            }
        } finally {
            c.disconnect()
        }
    }

    /** Uploads [file] to the hub and returns the metadata for a `file.offer` message. */
    fun upload(file: File, displayName: String = file.name): FileMeta {
        val md = MessageDigest.getInstance("SHA-256")
        FileInputStream(file).use { i ->
            val buf = ByteArray(64 * 1024)
            while (true) { val n = i.read(buf); if (n < 0) break; md.update(buf, 0, n) }
        }
        val sha = HubCrypto.hex(md.digest())
        val size = file.length()
        val fid = HubCrypto.randomHex(16)
        val c = open("PUT", "/v1/files/$fid", timeoutMs = 3_600_000)
        try {
            c.doOutput = true
            c.setFixedLengthStreamingMode(size)
            c.setRequestProperty("Content-Type", "application/octet-stream")
            c.outputStream.use { out ->
                FileInputStream(file).use { i ->
                    val buf = ByteArray(64 * 1024)
                    while (true) { val n = i.read(buf); if (n < 0) break; out.write(buf, 0, n) }
                }
            }
            if (c.responseCode !in 200..299) throw java.io.IOException("hub said ${c.responseCode}")
        } finally {
            c.disconnect()
        }
        return FileMeta(fid, displayName, size, sha)
    }

    /** Downloads into [dest] (written via a .part file) and verifies size and SHA-256. */
    fun download(meta: FileMeta, dest: File) {
        val part = File(dest.path + ".part")
        val md = MessageDigest.getInstance("SHA-256")
        var got = 0L
        val c = open("GET", "/v1/files/${meta.fileId}", timeoutMs = 3_600_000)
        try {
            if (c.responseCode != 200) throw java.io.IOException("hub said ${c.responseCode}")
            c.inputStream.use { i ->
                FileOutputStream(part).use { out ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        val n = i.read(buf)
                        if (n < 0) break
                        out.write(buf, 0, n); md.update(buf, 0, n); got += n
                        if (got > meta.size) break
                    }
                }
            }
        } finally {
            c.disconnect()
        }
        if (got != meta.size || HubCrypto.hex(md.digest()) != meta.sha256) {
            part.delete()
            throw java.io.IOException("file arrived damaged")
        }
        if (!part.renameTo(dest)) { part.delete(); throw java.io.IOException("could not save file") }
    }

    private fun enc(s: String) = URLEncoder.encode(s, "UTF-8")
}
