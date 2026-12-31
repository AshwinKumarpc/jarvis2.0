package com.example.jarvis

import android.app.Activity
import android.content.ContentResolver
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.OpenableColumns
import android.widget.Toast
import java.io.File

/**
 * Android "Share" sheet target: share any file / photo to JARVIS and it goes to your laptop (or the first
 * online device) through the Hub. No screen of its own; it shows a short toast and closes.
 */
class ShareReceiverActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val prefs = Prefs(this)
        val uri: Uri? = if (intent?.action == Intent.ACTION_SEND) {
            @Suppress("DEPRECATION") intent.getParcelableExtra(Intent.EXTRA_STREAM)
        } else null
        val text = intent?.getStringExtra(Intent.EXTRA_TEXT)

        if (!prefs.hubConfigured) {
            toast("Set up Connected devices in JARVIS first.")
            finish(); return
        }
        if (uri == null && text.isNullOrBlank()) { toast("Nothing to send."); finish(); return }

        val app = applicationContext
        val main = Handler(Looper.getMainLooper())
        toast("Sending with JARVIS...")
        Thread {
            var err: String? = null
            try {
                val mgr = HubManager(app, prefs, object : HubManager.Host {
                    override fun say(text: String) {}
                    override fun runLocal(cmd: Command, reply: (String) -> Unit) {}
                    override fun ask(question: String, reply: (String) -> Unit) {}
                })
                val tmp = File(app.cacheDir, "share-" + HubCrypto.randomHex(6))
                val name: String
                if (uri != null) {
                    name = displayName(app.contentResolver, uri)
                    val input = app.contentResolver.openInputStream(uri) ?: throw java.io.IOException("cannot open")
                    input.use { i -> tmp.outputStream().use { o -> i.copyTo(o) } }
                } else {
                    name = "shared-text.txt"
                    tmp.writeText(text ?: "")
                }
                try { err = mgr.shareBlocking(tmp, name, null) } finally { tmp.delete() }
            } catch (e: Exception) {
                err = "Couldn't read that file."
            }
            main.post {
                toast(err ?: "Sent.")
                finish()
            }
        }.start()
    }

    private fun displayName(cr: ContentResolver, uri: Uri): String {
        try {
            cr.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) c.getString(0)?.let { if (it.isNotBlank()) return it }
            }
        } catch (_: Exception) {}
        return uri.lastPathSegment?.substringAfterLast('/') ?: "file"
    }

    private fun toast(t: String) = Toast.makeText(applicationContext, t, Toast.LENGTH_LONG).show()
}
