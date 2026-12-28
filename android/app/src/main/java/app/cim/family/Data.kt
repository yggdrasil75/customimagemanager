package app.cim.family

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import okhttp3.Call
import okhttp3.EventListener
import okhttp3.MediaType
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.InputStream
import java.util.UUID
import java.util.concurrent.TimeUnit

/** @brief Keys and settings. The private key never leaves the hardware-backed
 *  EncryptedSharedPreferences; a device backup does not carry it. */
class Prefs(ctx: Context) {
    private val appCtx: Context = ctx.applicationContext
    /** @brief A string resource in the phone's language (for code with no Context of its own). */
    fun str(id: Int, vararg args: Any?): String = appCtx.getString(id, *args)
    /** @brief The app's files dir (the JSON answer cache lives under it). */
    val filesDir: java.io.File get() = appCtx.filesDir
    /** @brief The app's cache dir (sealed uploads are staged under it). */
    val cacheDir: java.io.File get() = appCtx.cacheDir
    private val p = EncryptedSharedPreferences.create(
        ctx, "cim_family_secure",
        MasterKey.Builder(ctx).setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build(),
        EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
        EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM)

    val privateKey: ByteArray
        get() {
            p.getString("priv", null)?.let { return Crypto.b64d(it) }
            val k = Crypto.generatePrivateKey()
            p.edit().putString("priv", Crypto.b64e(k)).apply()
            return k
        }
    val publicKey: ByteArray get() = Crypto.publicKey(privateKey)

    /** This device's identity as a peer: the name the server knows it by, its
     *  instance id, and the secret the server must present to us. */
    val deviceId: String get() = p.getString("device_id", null) ?: UUID.randomUUID().toString().replace("-", "").also { p.edit().putString("device_id", it).apply() }
    var deviceName: String
        get() = p.getString("device_name", "") ?: ""
        set(v) = p.edit().putString("device_name", v).apply()
    val keyIn: String get() = p.getString("key_in", null) ?: Crypto.b64e(ByteArray(32).also { java.security.SecureRandom().nextBytes(it) }).also { p.edit().putString("key_in", it).apply() }

    // the server, from its pairing code
    var serverName: String get() = p.getString("srv_name", "") ?: ""; set(v) = p.edit().putString("srv_name", v).apply()
    var serverUrl: String get() = p.getString("srv_url", "") ?: ""; set(v) = p.edit().putString("srv_url", v).apply()
    var serverPub: ByteArray? get() = p.getString("srv_pub", null)?.let { Crypto.b64d(it) }; set(v) = p.edit().putString("srv_pub", v?.let { Crypto.b64e(it) }).apply()
    var serverKey: String get() = p.getString("srv_key", "") ?: ""; set(v) = p.edit().putString("srv_key", v).apply()
    var serverId: String get() = p.getString("srv_id", "") ?: ""; set(v) = p.edit().putString("srv_id", v).apply()
    // the server account this phone acts as (from /ping; empty on servers without accounts)
    var accountName: String get() = p.getString("srv_account", "") ?: ""; set(v) = p.edit().putString("srv_account", v).apply()
    var accountScope: String get() = p.getString("srv_scope", "") ?: ""; set(v) = p.edit().putString("srv_scope", v).apply()
    // a remote-access code may carry no URL at all: the link finds the server
    val paired: Boolean get() = (serverUrl.isNotEmpty() || localUrl.isNotEmpty() || remoteUrl.isNotEmpty() || remotePaired) &&
        serverPub != null && serverKey.isNotEmpty()

    // -- how to reach the server (reach.kt; Settings -> Connection), each on or off --------
    /** Home network: the server's local address (found again on the network when it moves). */
    var localOn: Boolean get() = conn().getBoolean("conn_local_on", false); set(v) = p.edit().putBoolean("conn_local_on", v).apply()
    var localUrl: String get() = conn().getString("conn_local_url", "") ?: ""; set(v) = p.edit().putString("conn_local_url", v.trim().trimEnd('/')).apply()
    /** An address that works from anywhere (your domain). */
    var urlOn: Boolean get() = conn().getBoolean("conn_url_on", false); set(v) = p.edit().putBoolean("conn_url_on", v).apply()
    var remoteUrl: String get() = conn().getString("conn_url", "") ?: ""; set(v) = p.edit().putString("conn_url", v.trim().trimEnd('/')).apply()
    /** Indirect: the remote link through gateways / the DHT ([remoteEnabled] is the same switch). */
    var indirectOn: Boolean get() = remoteEnabled; set(v) { remoteEnabled = v }
    /** Gateways added on this phone (host:port lines), on top of the server's own list. */
    var myGateways: String get() = p.getString("remote_gw_mine", "") ?: ""; set(v) = p.edit().putString("remote_gw_mine", v).apply()

    /** @brief The settings, with the one address of older versions split into the home /
     *  anywhere slots on first use (a home address goes to local, anything else to url). */
    private fun conn(): android.content.SharedPreferences {
        if (!p.contains("conn_v2")) {
            val e = p.edit().putBoolean("conn_v2", true)
            val u = (p.getString("srv_url", "") ?: "").trim().trimEnd('/')
            if (u.isNotEmpty()) {
                if (Reach.classify(u) == Reach.LOCAL) e.putString("conn_local_url", u).putBoolean("conn_local_on", true)
                else e.putString("conn_url", u).putBoolean("conn_url_on", true)
            }
            e.apply()
        }
        return p
    }

    /** @brief An address from a pairing code / QR into its slot (and that way switched on). */
    fun adoptAddress(url: String) {
        val u = url.trim().trimEnd('/')
        if (u.isEmpty()) return
        conn()
        if (Reach.classify(u) == Reach.LOCAL) { localUrl = u; localOn = true } else { remoteUrl = u; urlOn = true }
    }
    /** The last pairing code was a remote-access one (it may carry no URL). */
    var remotePaired: Boolean get() = p.getBoolean("remote_paired", false); set(v) = p.edit().putBoolean("remote_paired", v).apply()

    var wifiOnly: Boolean get() = p.getBoolean("wifi_only", true); set(v) = p.edit().putBoolean("wifi_only", v).apply()
    var chargingOnly: Boolean get() = p.getBoolean("charging_only", false); set(v) = p.edit().putBoolean("charging_only", v).apply()
    var uploadVideos: Boolean get() = p.getBoolean("upload_videos", true); set(v) = p.edit().putBoolean("upload_videos", v).apply()
    var paused: Boolean get() = p.getBoolean("paused", false); set(v) = p.edit().putBoolean("paused", v).apply()
    var lastRun: Long get() = p.getLong("last_run", 0); set(v) = p.edit().putLong("last_run", v).apply()
    var lastError: String get() = p.getString("last_error", "") ?: ""; set(v) = p.edit().putString("last_error", v).apply()

    // remote access (Remote.kt): the direct link used when the server URL doesn't answer
    // off until the user turns it on, or the server says its Remote access is on (and the user never chose)
    var remoteEnabled: Boolean get() = if (p.contains("remote_on")) p.getBoolean("remote_on", false) else remoteServerOn
        set(v) = p.edit().putBoolean("remote_on", v).apply()
    var remoteServerOn: Boolean get() = p.getBoolean("remote_srv_on", false); set(v) = p.edit().putBoolean("remote_srv_on", v).apply()
    var remoteGateways: String get() = p.getString("remote_gw", null) ?: Remote.DEFAULT_GATEWAYS.joinToString("\n"); set(v) = p.edit().putString("remote_gw", v).apply()
    var remoteStun: String get() = p.getString("remote_stun", null) ?: Remote.DEFAULT_STUN.joinToString("\n"); set(v) = p.edit().putString("remote_stun", v).apply()
    var remoteDht: Boolean get() = p.getBoolean("remote_dht", false); set(v) = p.edit().putBoolean("remote_dht", v).apply()
    var remoteConfigAt: Long get() = p.getLong("remote_cfg_at", 0); set(v) = p.edit().putLong("remote_cfg_at", v).apply()
    var linkStatus: String get() = p.getString("link_status", "") ?: ""; set(v) = p.edit().putString("link_status", v).apply()

    // on-device semantic search (ondevice.kt): off until the user turns it on
    /** DHT node id + nodes from the last remote link (link.kt Dht.exportState): a warm start. */
    var dhtState: String get() = p.getString("dht_state", "") ?: ""; set(v) = p.edit().putString("dht_state", v).apply()
    /** Where the server answered over the remote link last time ("ip:port" lines, Link.serverAddrs). */
    var lastServerAddrs: String get() = p.getString("link_last_server", "") ?: ""; set(v) = p.edit().putString("link_last_server", v).apply()

    var onDeviceSearch: Boolean get() = p.getBoolean("od_search", false); set(v) = p.edit().putBoolean("od_search", v).apply()
    var embedModelUrl: String get() = p.getString("od_model_url", null)?.takeIf { it.isNotBlank() } ?: OnDevice.DEFAULT_URL
        set(v) = p.edit().putString("od_model_url", v).apply()
    /** Index in the background only while charging. */
    var embedChargingOnly: Boolean get() = p.getBoolean("od_charging", true); set(v) = p.edit().putBoolean("od_charging", v).apply()

    fun applyPairing(code: String) {
        val d = try { Crypto.parsePairingCode(code) }
            catch (e: IllegalArgumentException) { throw IllegalArgumentException(str(R.string.pairing_bad_code, e.message)) }
        if (d.pub.contentEquals(publicKey)) throw IllegalArgumentException(str(R.string.pairing_own_code))
        serverName = d.name; serverUrl = d.url; serverPub = d.pub; serverKey = d.key; serverId = d.id
        adoptAddress(d.url)
        // How the server asked to be reached. "remote": its gateways / the DHT when the
        // URL doesn't answer (or there is no URL); "lan": this address only, no link.
        if (d.reach == null) remotePaired = false
        d.reach?.let { ra ->
            val mode = ra.optString("mode")
            remoteEnabled = mode != "lan"
            if (mode == "lan") urlOn = false
            remotePaired = mode != "lan"
            remoteDht = mode != "lan" && ra.optBoolean("dht", false)
            ra.optJSONArray("gw")?.let { a -> remoteGateways = (0 until a.length()).joinToString("\n") { a.getString(it) } }
            ra.optJSONArray("stun")?.let { a -> if (a.length() > 0) remoteStun = (0 until a.length()).joinToString("\n") { a.getString(it) } }
            if (mode != "lan") remoteServerOn = true
            remoteConfigAt = System.currentTimeMillis()
        }
        // The server authenticates us by the name ITS peer row carries; adopt it.
        if (d.peerName.isNotEmpty()) deviceName = d.peerName
    }

    fun myPairingCode(): String = Crypto.makePairingCode(deviceName, "", publicKey, keyIn, deviceId)

    /** @brief "Paired as <account> (...)" for the Settings screen, or "" when unknown. */
    fun accountLabel(): String = if (accountName.isEmpty()) "" else
        "Paired as $accountName" + (if (accountScope == "all") " (sees everything that account can see)" else " (sees that account's personal folder only)")

    fun unpair() { p.edit().remove("srv_name").remove("srv_url").remove("srv_pub").remove("srv_key").remove("srv_id")
        .remove("srv_account").remove("srv_scope").remove("caps").remove("remote_paired")
        .remove("conn_local_url").remove("conn_url").remove("conn_local_on").remove("conn_url_on").apply() }

    // -- v2: server capabilities, media cache and downloads ---------------------
    /** Last inbound/caps answer as JSON ("" = never fetched; a v1 server stores Caps.V1). */
    var capsJson: String get() = p.getString("caps", "") ?: ""; set(v) = p.edit().putString("caps", v).apply()
    /** Seconds of forward playback kept in the cache ahead of the play position. */
    var audioAheadMin: Int get() = p.getInt("ahead_audio_min", 30); set(v) = p.edit().putInt("ahead_audio_min", v).apply()
    var videoAheadMin: Int get() = p.getInt("ahead_video_min", 10); set(v) = p.edit().putInt("ahead_video_min", v).apply()
    /** Streaming cache size cap (the LRU cache; offline downloads are not counted). */
    var cacheMb: Int get() = p.getInt("cache_mb", 1024); set(v) = p.edit().putInt("cache_mb", v).apply()
    /** Play from the server over mobile data (off: only cached / downloaded media plays there). */
    var cellularStreaming: Boolean get() = p.getBoolean("cell_stream", true); set(v) = p.edit().putBoolean("cell_stream", v).apply()
    /** Read ahead (prefetch the queue) over mobile data. */
    var cellularPrefetch: Boolean get() = p.getBoolean("cell_prefetch", false); set(v) = p.edit().putBoolean("cell_prefetch", v).apply()
    /** Offline downloads only on unmetered networks. */
    var downloadsWifiOnly: Boolean get() = p.getBoolean("dl_wifi_only", true); set(v) = p.edit().putBoolean("dl_wifi_only", v).apply()

    companion object {
        @Volatile private var shared: Prefs? = null

        /** @brief One instance per process: opening EncryptedSharedPreferences is slow. */
        fun get(ctx: Context): Prefs = shared ?: synchronized(this) {
            shared ?: Prefs(ctx.applicationContext).also { shared = it }
        }
    }
}

/** @brief Local bookkeeping: which MediaStore items are uploaded, and per-bucket policy. */
class Db(ctx: Context) : SQLiteOpenHelper(ctx, "cim_family.db", null, 2) {
    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("""CREATE TABLE uploaded (
            media_id INTEGER PRIMARY KEY, sha TEXT, bucket TEXT, name TEXT, size INTEGER,
            rel_path TEXT DEFAULT '', uploaded_at INTEGER, purged INTEGER DEFAULT 0, orig INTEGER DEFAULT 1)""")
        db.execSQL("CREATE INDEX idx_up_sha ON uploaded(sha)")
        db.execSQL("CREATE TABLE folders (bucket TEXT PRIMARY KEY, policy TEXT NOT NULL DEFAULT 'off', display TEXT)")
        db.execSQL("CREATE TABLE failures (media_id INTEGER PRIMARY KEY, attempts INTEGER, error TEXT, at INTEGER)")
    }
    override fun onUpgrade(db: SQLiteDatabase, o: Int, n: Int) {
        // v2: uploads before this version may be Android's location-redacted copy
        // (orig=0); the worker re-checks them against the original.
        if (o < 2) db.execSQL("ALTER TABLE uploaded ADD COLUMN orig INTEGER DEFAULT 0")
    }

    fun policy(bucket: String): String = readableDatabase.rawQuery("SELECT policy FROM folders WHERE bucket=?", arrayOf(bucket)).use {
        if (it.moveToFirst()) it.getString(0) else "off"
    }
    fun policies(): Map<String, String> = readableDatabase.rawQuery("SELECT bucket, policy FROM folders", null).use { c ->
        val m = HashMap<String, String>(); while (c.moveToNext()) m[c.getString(0)] = c.getString(1); m
    }
    fun setPolicy(bucket: String, display: String, policy: String) {
        writableDatabase.execSQL("INSERT OR REPLACE INTO folders(bucket, policy, display) VALUES (?,?,?)", arrayOf(bucket, policy, display))
    }
    fun isUploaded(mediaId: Long): Boolean = readableDatabase.rawQuery("SELECT 1 FROM uploaded WHERE media_id=?", arrayOf(mediaId.toString())).use { it.moveToFirst() }
    fun markUploaded(mediaId: Long, sha: String, bucket: String, name: String, size: Long, relPath: String) {
        val v = ContentValues().apply {
            put("media_id", mediaId); put("sha", sha); put("bucket", bucket); put("name", name); put("size", size)
            put("rel_path", relPath); put("uploaded_at", System.currentTimeMillis()); put("orig", 1)
        }
        writableDatabase.insertWithOnConflict("uploaded", null, v, SQLiteDatabase.CONFLICT_REPLACE)
        writableDatabase.delete("failures", "media_id=?", arrayOf(mediaId.toString()))
    }
    fun markFailed(mediaId: Long, error: String) {
        writableDatabase.execSQL("INSERT INTO failures(media_id, attempts, error, at) VALUES (?,1,?,?) " +
                "ON CONFLICT(media_id) DO UPDATE SET attempts=attempts+1, error=excluded.error, at=excluded.at",
            arrayOf(mediaId, error.take(300), System.currentTimeMillis()))
    }
    fun failureBackoffOk(mediaId: Long): Boolean = readableDatabase.rawQuery("SELECT attempts, at FROM failures WHERE media_id=?", arrayOf(mediaId.toString())).use {
        if (!it.moveToFirst()) true else {
            val wait = minOf(6 * 3600_000L, 60_000L shl minOf(it.getInt(0), 8))
            System.currentTimeMillis() - it.getLong(1) > wait
        }
    }
    /** @brief Uploads made before originals were read (maybe redacted), still on the phone. */
    fun unverified(limit: Int = 200): List<Pair<Long, String>> = readableDatabase.rawQuery(
        "SELECT media_id, sha FROM uploaded WHERE orig=0 AND purged=0 LIMIT $limit", null).use { c ->
        val out = ArrayList<Pair<Long, String>>(); while (c.moveToNext()) out.add(c.getLong(0) to c.getString(1)); out
    }
    fun markVerified(mediaId: Long) { writableDatabase.execSQL("UPDATE uploaded SET orig=1 WHERE media_id=?", arrayOf(mediaId)) }
    fun unverifiedCount(): Int = readableDatabase.rawQuery("SELECT COUNT(*) FROM uploaded WHERE orig=0 AND purged=0", null).use { it.moveToFirst(); it.getInt(0) }

    /** @brief Uploaded items in "upload & purge" buckets still on the phone. */
    fun purgeCandidates(): List<Long> = readableDatabase.rawQuery(
        "SELECT u.media_id FROM uploaded u JOIN folders f ON f.bucket=u.bucket WHERE f.policy='purge' AND u.purged=0", null).use { c ->
        val out = ArrayList<Long>(); while (c.moveToNext()) out.add(c.getLong(0)); out
    }
    fun markPurged(ids: Collection<Long>) {
        if (ids.isEmpty()) return
        writableDatabase.execSQL("UPDATE uploaded SET purged=1 WHERE media_id IN (${ids.joinToString(",")})")
    }
    fun counts(): Pair<Int, Int> {
        val up = readableDatabase.rawQuery("SELECT COUNT(*) FROM uploaded", null).use { it.moveToFirst(); it.getInt(0) }
        val fail = readableDatabase.rawQuery("SELECT COUNT(*) FROM failures", null).use { it.moveToFirst(); it.getInt(0) }
        return up to fail
    }
    fun failures(limit: Int = 50): List<Triple<Long, Int, String>> = readableDatabase.rawQuery(
        "SELECT media_id, attempts, error FROM failures ORDER BY at DESC LIMIT $limit", null).use { c ->
        val out = ArrayList<Triple<Long, Int, String>>(); while (c.moveToNext()) out.add(Triple(c.getLong(0), c.getInt(1), c.getString(2) ?: "")); out
    }
    /** @brief Forget every failure: the next run tries those files again, without backoff. */
    fun clearFailures() { writableDatabase.delete("failures", null, null) }
}

open class ApiException(msg: String) : Exception(msg)

/** @brief The server refuses this phone's account (disabled, deleted, no owner, not
 *  permitted): retrying will not help until someone changes it on the server. */
class AccountException(msg: String) : ApiException(msg)

internal val ACCOUNT_CODES = setOf("account_disabled", "account_deleted", "no_owner", "forbidden")

/** @brief What [request] is for (Api puts it on its requests). */
private fun useOf(request: Request): Use = request.tag(Use::class.java) ?: Use.SCREEN

/** @brief Tells ScreenFirst while a request runs, its answer's body included. */
private object RunningCalls : EventListener() {
    override fun callStart(call: Call) = ScreenFirst.begin(useOf(call.request()))
    override fun callEnd(call: Call) = ScreenFirst.end(useOf(call.request()))
    override fun callFailed(call: Call, ioe: java.io.IOException) = ScreenFirst.end(useOf(call.request()))
}

/** @brief A piece of a background upload, sent in slices: a screen gets the connection
 *  between two of them. */
private class YieldingBody(private val type: MediaType, private val data: ByteArray, private val size: Int) : RequestBody() {
    override fun contentType(): MediaType = type
    override fun contentLength(): Long = size.toLong()
    override fun writeTo(sink: BufferedSink) {
        var at = 0
        while (at < size) {
            ScreenFirst.await(Use.BACKGROUND, ScreenFirst.SLICE_WAIT_MS)
            val n = minOf(SLICE, size - at)
            sink.write(data, at, n)
            sink.flush()
            at += n
        }
    }
    private companion object { const val SLICE = 64 * 1024 }
}

/** @brief Talks to the paired server. Every push is sealed to the server's pinned
 *  key; every read comes back sealed to ours. use: what its calls are for;
 *  more urgent ones go first, here (ScreenFirst) and on the server. */
class Api(private val prefs: Prefs, private val baseOverride: String? = null, private val use: Use = Use.SCREEN) {
    /** How many files this backup run sends: a big one lets the server's other uploads go first. */
    var batch = 0
    internal val http: OkHttpClient get() = HTTP
    // the paired URL when it answers, else the local end of the remote link (Remote.kt)
    private val base get() = (baseOverride ?: Remote.base(prefs)) + "/api/family_share/inbound"

    internal fun req(path: String): Request.Builder = Request.Builder().url(base + path)
        .header("X-Family-Peer", prefs.deviceName).header("X-Family-Key", prefs.serverKey)
        .header("X-CIM-Use", ScreenFirst.header(use)).tag(Use::class.java, use)
        .apply { if (batch > 0) header("X-Upload-Count", batch.toString()) }

    internal fun sealer() = Crypto.Sealer(prefs.privateKey, prefs.serverPub ?: throw ApiException(prefs.str(R.string.error_not_paired)))

    internal fun inner(extra: JSONObject): JSONObject = extra
        .put("ts", System.currentTimeMillis() / 1000.0).put("to", prefs.serverId).put("from", prefs.deviceId)

    private fun check(r: okhttp3.Response): okhttp3.Response {
        if (r.code == 401) throw ApiException(prefs.str(R.string.error_rejected, prefs.deviceName))
        if (r.code == 404) throw ApiException(prefs.str(R.string.error_no_endpoint))
        if (r.code == 403) {
            val j = try { JSONObject(r.body?.string() ?: "") } catch (e: Exception) { JSONObject() }
            val msg = j.optString("error", prefs.str(R.string.error_refused))
            if (j.optString("error_code") in ACCOUNT_CODES) throw AccountException(msg)
            throw ApiException(prefs.str(R.string.error_server_answered, 403, msg))
        }
        if (r.code >= 400) {
            val body = try { JSONObject(r.body?.string() ?: "").optString("error") } catch (e: Exception) { "" }
            throw ApiException(prefs.str(R.string.error_server_answered, r.code, body))
        }
        return r
    }

    internal fun openSealed(r: okhttp3.Response): Pair<ByteArray, String> {
        val env = r.header("X-Family-Env") ?: throw ApiException("unsealed response from server")
        val opener = Crypto.Opener(prefs.privateKey, prefs.serverPub!!, JSONObject(env))
        val data = r.body?.bytes() ?: ByteArray(0)
        return try { opener.openBytes(data) to (r.header("X-Family-Mime") ?: "application/octet-stream") }
        catch (e: CryptoException) { throw ApiException(keyTrouble(e)) }
    }

    /**
     * @brief Why a sealed answer didn't open, in words: the server seals to the key it has
     * pinned for this phone, so if that isn't this phone's key (the app was reinstalled,
     * or paired again from an old code without sending the server its new half) nothing
     * will ever open: "pair again". The same keys on both ends means the answer was
     * damaged on the way (a proxy, a dropped connection): trying again helps.
     */
    internal fun keyTrouble(e: CryptoException): String = try {
        val j = ping()
        val theirs = j.optString("peer_fingerprint")
        val mine = Crypto.fingerprint(prefs.publicKey)
        when {
            theirs.isNotEmpty() && theirs != mine -> prefs.str(R.string.error_key_mismatch, theirs, mine)
            j.optString("fingerprint").isNotEmpty() && prefs.serverPub != null &&
                j.optString("fingerprint") != Crypto.fingerprint(prefs.serverPub!!) -> prefs.str(R.string.error_server_key_changed)
            else -> prefs.str(R.string.error_damaged_reply, e.message)
        }
    } catch (x: Exception) { e.message ?: "decryption failed" }

    /** @brief Reachability + key check; also records which account the server runs us as. */
    fun ping(): JSONObject = http.newCall(req("/ping").get().build()).execute().use { r ->
        JSONObject(check(r).body!!.string()).also { j ->
            val a = j.optJSONObject("account")
            prefs.accountName = if (a == null) "" else a.optString("display_name").ifEmpty { a.optString("username") }
            prefs.accountScope = if (a == null) "" else a.optString("scope")
        }
    }

    data class PushResult(val stored: Boolean, val updated: Boolean, val duplicate: Boolean, val declined: Boolean,
                          val queued: Boolean, val needFile: Boolean, val filename: String)

    /** @brief file == null: metadata only (the server answers need_file if it lacks the bytes).
     *  sha is the SHA-256 of the original bytes; the server re-hashes what it
     *  decrypted and rejects a mismatch. replaces: shas of earlier (damaged)
     *  uploads of the same photo that this one supersedes. */
    fun push(sha: String, bucket: String, name: String, metadata: JSONObject, file: (() -> InputStream)?,
             replaces: List<String> = emptyList()): PushResult {
        val s = sealer()
        // the sealed file goes up first, in pieces (a raw or a video in one request is more
        // than a proxy in front of the server takes); the push then names the upload
        var upload: String? = null
        if (file != null) {
            val dir = File(prefs.cacheDir, "push").apply { mkdirs() }
            val sealed = File.createTempFile("push-", ".sealed", dir)
            try {
                sealed.outputStream().use { out -> file().use { s.sealStream(it, out) } }
                upload = uploadSealed(sealed)
            } finally {
                sealed.delete()
            }
        }
        // sealed after the upload: its timestamp must still be fresh when the push lands
        val meta = inner(JSONObject().put("origin_sha", sha).put("origin_id", prefs.deviceId)
            .put("folder", bucket).put("orig_name", name).put("metadata", metadata))
        if (file != null) meta.put("content_sha", sha)
        if (replaces.isNotEmpty()) meta.put("replaces", JSONArray(replaces))
        val mp = MultipartBody.Builder().setType(MultipartBody.FORM)
            .addFormDataPart("env", s.header.toString())
            .addFormDataPart("meta", s.sealMeta(meta))
        if (upload != null) mp.addFormDataPart("upload", upload)
        return http.newCall(req("/push").post(mp.build()).build()).execute().use { r ->
            val j = JSONObject(check(r).body!!.string())
            if (!j.optBoolean("ok")) throw ApiException(j.optString("error", "refused"))
            PushResult(j.optBoolean("stored"), j.optBoolean("updated"), j.optBoolean("duplicate"), j.optBoolean("declined"),
                j.optBoolean("queued"), j.optBoolean("need_file"), j.optString("filename"))
        }
    }

    /** @brief Send a sealed file through inbound/upload in the server's chunk size: a
     *  dropped connection asks how much arrived and goes on from there, a 409 takes
     *  the server's count. @return the upload id for the push. */
    private fun uploadSealed(f: File): String {
        val octet = "application/octet-stream".toMediaType()
        val open = http.newCall(req("/upload").post(ByteArray(0).toRequestBody(octet)).build()).execute().use { r ->
            JSONObject(check(r).body!!.string())
        }
        val id = open.getString("id")
        val chunk = open.optInt("chunk", DEFAULT_PUSH_CHUNK).let { if (it <= 0) DEFAULT_PUSH_CHUNK else it }
        val size = f.length()
        var offset = open.optLong("received", 0L)
        var fails = 0
        val buf = ByteArray(chunk)
        java.io.RandomAccessFile(f, "r").use { raf ->
            while (offset < size) {
                val n = minOf(chunk.toLong(), size - offset).toInt()
                raf.seek(offset)
                raf.readFully(buf, 0, n)
                val put = req("/upload/$id?offset=$offset").put(if (use == Use.BACKGROUND) YieldingBody(octet, buf, n) else buf.toRequestBody(octet, 0, n)).build()
                try {
                    http.newCall(put).execute().use { r ->
                        if (r.code == 409) {
                            offset = JSONObject(r.body?.string() ?: "{}").optLong("received", offset)
                            return@use
                        }
                        offset = JSONObject(check(r).body!!.string()).optLong("received", offset + n)
                        fails = 0
                    }
                } catch (e: java.io.IOException) {
                    // dropped connection: wait, ask how much arrived, go on from there
                    if (++fails >= PUSH_CHUNK_RETRIES) throw e
                    Thread.sleep(1000L * fails)
                    try {
                        http.newCall(req("/upload/$id").get().build()).execute().use { r ->
                            offset = JSONObject(check(r).body!!.string()).optLong("received", offset)
                        }
                    } catch (x: java.io.IOException) { }
                }
            }
        }
        return id
    }

    /** @brief Which of these originals the server already has (batched, sealed both ways). */
    fun have(shas: List<String>): Set<String> {
        val s = sealer()
        val body = JSONObject().put("env", s.header).put("meta", s.sealMeta(inner(JSONObject().put("shas", JSONArray(shas)))))
        return http.newCall(req("/have").post(body.toString().toRequestBody("application/json".toMediaType())).build()).execute().use { r ->
            val (pt, _) = openSealed(check(r))
            val arr = JSONObject(String(pt)).optJSONArray("have") ?: JSONArray()
            (0 until arr.length()).map { arr.getString(it) }.toSet()
        }
    }

    data class Item(val path: String, val w: Int, val h: Int, val t: Double, val video: Boolean)

    fun timeline(offset: Int, limit: Int): Pair<List<Item>, Int> =
        http.newCall(req("/timeline?offset=$offset&limit=$limit").get().build()).execute().use { r ->
            val (pt, _) = openSealed(check(r))
            val j = JSONObject(String(pt))
            val arr = j.getJSONArray("files")
            (0 until arr.length()).map { i -> arr.getJSONObject(i).let { Item(it.getString("p"), it.optInt("w"), it.optInt("h"), it.optDouble("t"), it.optBoolean("v")) } } to j.optInt("total")
        }

    fun thumb(path: String): ByteArray = http.newCall(req("/thumb?p=" + java.net.URLEncoder.encode(path, "UTF-8")).get().build()).execute().use { r ->
        openSealed(check(r)).first
    }

    /** @brief Full file, decrypted straight to disk (videos never fit in RAM). */
    fun media(path: String, dst: File): String = http.newCall(req("/media?p=" + java.net.URLEncoder.encode(path, "UTF-8")).get().build()).execute().use { r ->
        check(r)
        val env = r.header("X-Family-Env") ?: throw ApiException("unsealed response from server")
        val opener = Crypto.Opener(prefs.privateKey, prefs.serverPub!!, JSONObject(env))
        dst.outputStream().use { out -> opener.openStream(r.body!!.byteStream(), out) }
        r.header("X-Family-Mime") ?: "application/octet-stream"
    }

    companion object {
        /** Piece size when the server doesn't say (it does: its upload chunk size). */
        private const val DEFAULT_PUSH_CHUNK = 8 shl 20
        private const val PUSH_CHUNK_RETRIES = 5
        /** One connection pool for every Api / ApiV2 instance. */
        private val HTTP: OkHttpClient = OkHttpClient.Builder()
            .eventListener(RunningCalls)
            .addInterceptor { chain ->
                val use = useOf(chain.request())
                ScreenFirst.await(use, if (use == Use.BACKGROUND) ScreenFirst.CALL_WAIT_MS else ScreenFirst.PLAYER_WAIT_MS)
                chain.proceed(chain.request())
            }
            .connectTimeout(20, TimeUnit.SECONDS).readTimeout(10, TimeUnit.MINUTES).writeTimeout(10, TimeUnit.MINUTES).build()
    }
}