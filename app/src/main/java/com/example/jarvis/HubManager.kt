package com.example.jarvis

import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream

/**
 * Connects this phone to your other JARVIS devices through the Hub: runs commands they send, sends and
 * receives files, and sends commands to them.
 *
 * Safety rules (all enforced here, on the phone, regardless of what the hub says):
 *  - only devices that know your Hub Key can talk to us (every message is HMAC-signed and checked);
 *  - "allowRemote" off  => nothing from other devices is executed;
 *  - calls / messages / screen taps / typing / sending files out of the phone need "allowRemoteSensitive";
 *  - emergency, all-clear, shutdown and device-to-device chaining can never be triggered remotely.
 */
class HubManager(
    private val context: Context,
    private val prefs: Prefs,
    private val host: Host,
) : HubClient.Listener {

    interface Host {
        /** Speak / log on this phone. Called on the main thread. */
        fun say(text: String)
        /** Run an already-parsed command on this phone; [reply] gets the result text. Main thread. */
        fun runLocal(cmd: Command, reply: (String) -> Unit)
        /** Answer an open question (AI / web). Main thread. */
        fun ask(question: String, reply: (String) -> Unit)
    }

    private companion object { const val MAX_RECEIVE_BYTES = 500L * 1024 * 1024 }

    private val main = Handler(Looper.getMainLooper())
    private var client: HubClient? = null
    @Volatile private var devices: List<HubDevice> = emptyList()

    val connected: Boolean get() = client?.connected == true

    fun start() {
        stop()
        if (!prefs.hubConfigured) return
        client = HubClient(prefs.hubUrl, prefs.hubKey, prefs.deviceId, prefs.deviceName, "phone", this).also { it.start() }
    }

    fun stop() {
        client?.stop()
        client = null
    }

    // ------------------------------------------------------------------ device lookup

    private fun refreshDevices(): List<HubDevice> {
        val c = client ?: return devices
        return try {
            c.devices().also {
                devices = it
                CommandParser.deviceNames = it.map { d -> d.name.lowercase() }.toSet()
            }
        } catch (_: Exception) {
            devices
        }
    }

    private fun findDevice(phrase: String): HubDevice? {
        val list = refreshDevices()
        val p = Fuzzy.norm(phrase)
        if (p.isEmpty()) return null
        list.firstOrNull { Fuzzy.norm(it.name) == p }?.let { return it }
        val kind = when (p.split(" ").first()) {
            "laptop", "computer", "pc", "desktop", "mac", "macbook", "notebook" -> "laptop"
            "phone", "mobile" -> "phone"
            "tablet", "ipad" -> "tablet"
            else -> null
        }
        if (kind != null) {
            val ofKind = list.filter { it.type == kind || (kind == "laptop" && it.type == "desktop") }
            // Prefer a device that is online.
            (ofKind.firstOrNull { it.online } ?: ofKind.firstOrNull())?.let { return it }
        }
        return list.maxByOrNull { Fuzzy.score(p, it.name) }?.takeIf { Fuzzy.score(p, it.name) >= 60 }
    }

    private fun nameOf(id: String) = devices.firstOrNull { it.id == id }?.name ?: "another device"

    // ------------------------------------------------------------------ commands spoken on this phone

    /** Handles Remote / SendFile / FetchFile / ListDevices. Called from the main thread; replies go to [say]. */
    fun handle(cmd: Command, say: (String) -> Unit) {
        val sir = prefs.honorific
        if (!prefs.hubConfigured) {
            say("My devices link isn't set up yet, $sir. Open the app and fill in the Connected devices card.")
            return
        }
        val c = client ?: run { start(); client }
        if (c == null) { say("The device link is unavailable."); return }
        Thread {
            try {
                when (cmd) {
                    is Command.ListDevices -> {
                        val list = refreshDevices()
                        reply(say, if (list.isEmpty()) "No other devices have connected yet, $sir."
                        else list.joinToString(". ") { it.name + if (it.online) " is online" else " is offline" } + ".")
                    }
                    is Command.Remote -> {
                        val d = findDevice(cmd.device) ?: return@Thread reply(say, "I don't know a device called ${cmd.device}, $sir.")
                        c.send(d.id, "cmd", JSONObject().put("text", cmd.text))
                        reply(say, "Asked ${d.name}${if (d.online) "" else " (offline; it only runs if it reconnects within a few minutes)"}.")
                    }
                    is Command.SendFile -> {
                        val d = findDevice(cmd.to) ?: return@Thread reply(say, "I don't know a device called ${cmd.to}, $sir.")
                        val f = LocalFiles.find(context, cmd.what) ?: return@Thread reply(say, "I couldn't find ${cmd.what} on this phone, $sir.")
                        reply(say, "Sending ${f.displayName} to ${d.name}.")
                        val tmp = f.copyToCache(context)
                        try {
                            val meta = c.upload(tmp, f.displayName)
                            c.send(d.id, "file.offer", meta.toJson())
                        } finally { tmp.delete() }
                        reply(say, "${f.displayName} is on its way to ${d.name}.")
                    }
                    is Command.FetchFile -> {
                        val d = findDevice(cmd.from) ?: return@Thread reply(say, "I don't know a device called ${cmd.from}, $sir.")
                        c.send(d.id, "file.request", JSONObject().put("query", cmd.what))
                        reply(say, "Asked ${d.name} for ${cmd.what}.")
                    }
                    else -> {}
                }
            } catch (e: NoSuchElementException) {
                reply(say, "The hub doesn't know that device, $sir.")
            } catch (e: Exception) {
                reply(say, "I couldn't reach the hub, $sir.")
            }
        }.start()
    }

    private fun reply(say: (String) -> Unit, text: String) { main.post { say(text) } }

    // ------------------------------------------------------------------ HubClient.Listener (background thread)

    private var announced = false

    override fun onConnection(connected: Boolean) {
        if (connected) {
            Thread { refreshDevices() }.start()
            if (!announced) { announced = true; main.post { host.say("Device link online.") } }
        }
    }

    override fun onMessage(from: String, type: String, body: JSONObject, envelopeId: String) {
        if (devices.none { it.id == from }) refreshDevices()
        when (type) {
            "cmd" -> onRemoteCommand(from, body.optString("text"), envelopeId)
            "result" -> if (prefs.allowRemote) main.post { host.say("${nameOf(from)}: ${body.optString("text")}") }
            "text" -> if (prefs.allowRemote) main.post { host.say("${nameOf(from)} says: ${body.optString("text")}") }
            "clipboard" -> if (prefs.allowRemote) {
                val t = body.optString("text")
                main.post {
                    try {
                        val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                        cm.setPrimaryClip(ClipData.newPlainText("JARVIS", t))
                        host.say("Clipboard received from ${nameOf(from)}.")
                    } catch (_: Exception) {}
                }
            }
            "file.offer" -> onFileOffer(from, body)
            "file.request" -> onFileRequest(from, body.optString("query"))
        }
    }

    private fun send(to: String, type: String, body: JSONObject) {
        try { client?.send(to, type, body) } catch (_: Exception) {}
    }

    private fun result(to: String, re: String, text: String) =
        send(to, "result", JSONObject().put("re", re).put("text", text))

    private fun onRemoteCommand(from: String, text: String, id: String) {
        if (!prefs.allowRemote) {
            result(from, id, "Remote control is switched off on ${prefs.deviceName}.")
            return
        }
        val cmd = CommandParser.parse(text)
        val blockedAlways = cmd is Command.Emergency || cmd is Command.AllClear || cmd is Command.Shutdown ||
            cmd is Command.Remote || cmd is Command.SendFile || cmd is Command.FetchFile || cmd is Command.Empty
        if (blockedAlways) {
            result(from, id, "That command can't be given remotely.")
            return
        }
        val everyday = cmd is Command.Flashlight || cmd is Command.Volume || cmd is Command.Ringer ||
            cmd is Command.Brightness || cmd is Command.Alarm || cmd is Command.Timer || cmd is Command.Media ||
            cmd is Command.Tell || cmd is Command.Greeting || cmd is Command.Thanks || cmd is Command.Help ||
            cmd is Command.OpenApp || cmd is Command.Question || cmd is Command.Unknown || cmd is Command.WebSearch
        if ((cmd.risk() == Command.Risk.HIGH || !everyday) && !prefs.allowRemoteSensitive) {
            result(from, id, "I need permission on ${prefs.deviceName} to do that remotely (calls, messages, taps, typing and reading notifications are off). " +
                "Turn on \"Allow sensitive remote commands\" in the app.")
            return
        }
        main.post {
            host.say("${nameOf(from)} asks: $text")
            val reply: (String) -> Unit = { r -> Thread { result(from, id, r) }.start() }
            when (cmd) {
                is Command.Question -> host.ask(cmd.text, reply)
                is Command.Unknown -> if (prefs.aiKey.isNotBlank()) host.ask(cmd.text, reply) else reply("I didn't understand that.")
                else -> host.runLocal(cmd, reply)
            }
        }
    }

    private fun onFileOffer(from: String, body: JSONObject) {
        if (!prefs.allowRemote) return
        val meta = FileMeta.from(body) ?: return
        val c = client ?: return
        if (meta.size > MAX_RECEIVE_BYTES || context.cacheDir.usableSpace < meta.size + 50_000_000L) {
            reply({ host.say(it) }, "A file from ${nameOf(from)} was too large to accept.")
            return
        }
        Thread {
            try {
                val tmp = File(context.cacheDir, "dl-" + HubCrypto.randomHex(6))
                c.download(meta, tmp)
                val where = LocalFiles.saveToDownloads(context, tmp, meta.name)
                tmp.delete()
                reply({ host.say(it) }, "Received ${meta.name} from ${nameOf(from)}. Saved in $where.")
            } catch (e: Exception) {
                reply({ host.say(it) }, "A file from ${nameOf(from)} failed to arrive.")
            }
        }.start()
    }

    private fun onFileRequest(from: String, query: String) {
        if (!prefs.allowRemote || !prefs.allowRemoteSensitive) {
            result(from, "", "Sending files from ${prefs.deviceName} to other devices is switched off.")
            return
        }
        val c = client ?: return
        Thread {
            try {
                val f = LocalFiles.find(context, query)
                if (f == null) { result(from, "", "I couldn't find $query on ${prefs.deviceName}."); return@Thread }
                val tmp = f.copyToCache(context)
                try { c.send(from, "file.offer", c.upload(tmp, f.displayName).toJson()) } finally { tmp.delete() }
                reply({ host.say(it) }, "Sent ${f.displayName} to ${nameOf(from)}.")
            } catch (e: Exception) {
                result(from, "", "Couldn't send that file.")
            }
        }.start()
    }

    // ------------------------------------------------------------------ used by the share-sheet receiver

    /** Uploads [file] and offers it to [deviceId]. Blocking. Returns an error message or null on success. */
    fun shareBlocking(file: File, displayName: String, targetPhrase: String?): String? {
        val c = client ?: HubClient(prefs.hubUrl, prefs.hubKey, prefs.deviceId, prefs.deviceName, "phone", this)
        return try {
            val list = c.devices()
            devices = list
            val target = (if (targetPhrase.isNullOrBlank()) null else findDevice(targetPhrase))
                ?: list.firstOrNull { it.online && (it.type == "laptop" || it.type == "desktop") }
                ?: list.firstOrNull { it.online }
                ?: list.firstOrNull()
                ?: return "No other device has connected to your hub yet."
            c.send(target.id, "file.offer", c.upload(file, displayName).toJson())
            null
        } catch (e: Exception) {
            "Couldn't reach the hub."
        }
    }
}

/** Finding, copying and saving files on the phone. */
class LocalFile(val uri: Uri, val displayName: String) {
    fun copyToCache(context: Context): File {
        val out = File(context.cacheDir, "up-" + HubCrypto.randomHex(6))
        val input = context.contentResolver.openInputStream(uri) ?: throw java.io.IOException("cannot open file")
        input.use { i -> out.outputStream().use { o -> i.copyTo(o) } }
        return out
    }
}

object LocalFiles {

    private fun clean(name: String): String =
        name.replace(Regex("[\\\\/:*?\"<>|\\u0000]"), "_").trim().trimStart('.').ifEmpty { "file" }

    /**
     * Resolves "latest photo", "latest screenshot", "latest download", "latest video" or part of a file name.
     * Needs media-read permission (the app asks for it in setup); without it returns null.
     */
    fun find(context: Context, description: String): LocalFile? {
        val q = description.lowercase().trim()
        return try {
            val cr = context.contentResolver
            val files = if (Build.VERSION.SDK_INT >= 29) MediaStore.Files.getContentUri(MediaStore.VOLUME_EXTERNAL) else MediaStore.Files.getContentUri("external")
            val (collection, extraSel, extraArgs) = when {
                Regex("screenshot").containsMatchIn(q) -> Triple(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, "(${MediaStore.MediaColumns.DISPLAY_NAME} LIKE ? OR ${MediaStore.MediaColumns.DISPLAY_NAME} LIKE ?)", arrayOf("%screenshot%", "%Screenshot%"))
                Regex("photo|picture|pic|image|selfie").containsMatchIn(q) -> Triple(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, null, emptyArray<String>())
                Regex("video|clip|recording").containsMatchIn(q) -> Triple(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, null, emptyArray<String>())
                Regex("song|music|audio").containsMatchIn(q) -> Triple(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, null, emptyArray<String>())
                Regex("^(latest|last|recent|newest)\\s+(download|file|document)s?$").containsMatchIn(q) ->
                    Triple(files, null, emptyArray<String>())
                else -> Triple(
                    files,
                    "${MediaStore.MediaColumns.DISPLAY_NAME} LIKE ?",
                    arrayOf("%" + q.replace(Regex("^(the|my|a)\\s+"), "").replace(' ', '%') + "%"),
                )
            }
            val proj = arrayOf(MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME)
            val order = "${MediaStore.MediaColumns.DATE_ADDED} DESC"
            cr.query(collection, proj, extraSel, extraArgs.takeIf { extraSel != null }, order)?.use { c ->
                if (c.moveToFirst()) {
                    val id = c.getLong(0)
                    return LocalFile(Uri.withAppendedPath(collection, id.toString()), c.getString(1) ?: "file")
                }
            }
            null
        } catch (_: Exception) {
            null
        }
    }

    /** Saves [src] into Downloads/JARVIS (API 29+, via MediaStore) or the app's own downloads folder. Returns a short description. */
    fun saveToDownloads(context: Context, src: File, name: String): String {
        val safe = clean(File(name).name)
        if (Build.VERSION.SDK_INT >= 29) {
            val values = ContentValues().apply {
                put(MediaStore.MediaColumns.DISPLAY_NAME, safe)
                put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/JARVIS")
                put(MediaStore.MediaColumns.IS_PENDING, 1)
            }
            val cr = context.contentResolver
            val uri = cr.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: throw java.io.IOException("cannot save")
            cr.openOutputStream(uri)!!.use { o -> FileInputStream(src).use { it.copyTo(o) } }
            values.clear()
            values.put(MediaStore.MediaColumns.IS_PENDING, 0)
            cr.update(uri, values, null, null)
            return "Downloads/JARVIS"
        }
        val dir = File(context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), "JARVIS").apply { mkdirs() }
        var dest = File(dir, safe)
        var n = 1
        while (dest.exists()) { dest = File(dir, "${dest.nameWithoutExtension} ($n).${dest.extension}".removeSuffix(".")); n++ }
        src.copyTo(dest)
        return dest.parentFile?.absolutePath ?: "the JARVIS folder"
    }
}
