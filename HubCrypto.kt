package com.example.jarvis

import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * The cryptography of the JARVIS Hub protocol. Pure Kotlin/JDK (no Android imports) so it can be tested on a
 * plain JVM against the Python implementation (desktop/hubproto.py). Wire format:
 *
 *   auth  = hex(sha256("jarvis-auth:" + hubKey))    sent to the hub in X-Jarvis-Auth
 *   sign  = sha256("jarvis-sign:" + hubKey)         never leaves the device; keys the HMAC
 *   sig   = hex(HMAC-SHA256(sign, "id|from|to|ts|type|body"))      body is the JSON *text*, signed as-is
 */
class HubKeys(hubKey: String) {
    val auth: String = HubCrypto.hex(HubCrypto.sha256(("jarvis-auth:$hubKey").toByteArray(Charsets.UTF_8)))
    internal val sign: ByteArray = HubCrypto.sha256(("jarvis-sign:$hubKey").toByteArray(Charsets.UTF_8))
}

data class Envelope(
    val id: String,
    val from: String,
    val to: String,
    val ts: Long,
    val type: String,
    val body: String,
    val sig: String,
)

object HubCrypto {
    const val MAX_SKEW_MS = 5 * 60 * 1000L
    private val rng = SecureRandom()

    fun sha256(b: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").digest(b)

    fun hex(b: ByteArray): String {
        val sb = StringBuilder(b.size * 2)
        for (x in b) {
            val v = x.toInt() and 0xff
            sb.append("0123456789abcdef"[v ushr 4]).append("0123456789abcdef"[v and 15])
        }
        return sb.toString()
    }

    fun randomHex(bytes: Int): String = ByteArray(bytes).also { rng.nextBytes(it) }.let { hex(it) }

    fun signature(keys: HubKeys, id: String, from: String, to: String, ts: Long, type: String, body: String): String {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(keys.sign, "HmacSHA256"))
        val msg = listOf(id, from, to, ts.toString(), type, body).joinToString("|")
        return hex(mac.doFinal(msg.toByteArray(Charsets.UTF_8)))
    }

    fun make(keys: HubKeys, from: String, to: String, type: String, bodyJson: String, now: Long = System.currentTimeMillis()): Envelope {
        val id = randomHex(8)
        return Envelope(id, from, to, now, type, bodyJson, signature(keys, id, from, to, now, type, bodyJson))
    }

    private fun constantTimeEquals(a: String, b: String): Boolean =
        MessageDigest.isEqual(a.toByteArray(Charsets.UTF_8), b.toByteArray(Charsets.UTF_8))

    /** Checks signature + freshness + replay. */
    class Verifier(private val keys: HubKeys) {
        private val seen = HashMap<String, Long>()

        @Synchronized
        fun accept(e: Envelope, now: Long = System.currentTimeMillis()): Boolean {
            val expected = signature(keys, e.id, e.from, e.to, e.ts, e.type, e.body)
            if (!constantTimeEquals(expected, e.sig)) return false
            if (Math.abs(now - e.ts) > MAX_SKEW_MS) return false
            val it = seen.entries.iterator()
            while (it.hasNext()) if (now - it.next().value > 2 * MAX_SKEW_MS) it.remove()
            if (seen.containsKey(e.id)) return false
            seen[e.id] = now
            return true
        }
    }
}
