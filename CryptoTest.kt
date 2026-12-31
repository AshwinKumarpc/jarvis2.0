import com.example.jarvis.*

fun main() {
    var fails = 0
    fun check(n: String, a: Any?, b: Any?) { if (a != b) { fails++; println("FAIL $n\n  $a\n  $b") } }
    val args = java.io.File(System.getProperty("vecfile")!!).readText(Charsets.UTF_8).split("\n")   // key, auth, id, from, to, ts, type, body, sig  (from Python)
    val keys = HubKeys(args[0])
    check("auth", keys.auth, args[1])
    check("sig matches python", HubCrypto.signature(keys, args[2], args[3], args[4], args[5].toLong(), args[6], args[7]), args[8])
    val env = Envelope(args[2], args[3], args[4], args[5].toLong(), args[6], args[7], args[8])
    val now = args[5].toLong() + 1000
    check("accept python-made", HubCrypto.Verifier(keys).accept(env, now), true)
    val v = HubCrypto.Verifier(keys)
    check("first ok", v.accept(env, now), true); check("replay rejected", v.accept(env, now), false)
    check("tampered body", HubCrypto.Verifier(keys).accept(env.copy(body = env.body + " "), now), false)
    check("tampered to", HubCrypto.Verifier(keys).accept(env.copy(to = "x"), now), false)
    check("stale", HubCrypto.Verifier(keys).accept(env, now + 6 * 60 * 1000), false)
    check("wrong key", HubCrypto.Verifier(HubKeys("other")).accept(env, now), false)
    val mine = HubCrypto.make(keys, "phone-1", "laptop-1", "cmd", "{\"text\":\"héllo ✓\"}")
    java.io.File("mine.txt").writeText(listOf(mine.id, mine.from, mine.to, mine.ts, mine.type, mine.body, mine.sig).joinToString("\u0001"), Charsets.UTF_8)
    println(if (fails == 0) "crypto: all ok" else "crypto: $fails failed")
    if (fails > 0) System.exit(1)
}
