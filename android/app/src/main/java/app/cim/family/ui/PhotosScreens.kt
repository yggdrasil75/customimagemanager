@file:OptIn(ExperimentalMaterial3Api::class)

package app.cim.family.ui

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Build
import android.util.LruCache
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.PhoneAndroid
import androidx.compose.material.icons.filled.PlayCircle
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import app.cim.family.Api
import app.cim.family.Bucket
import app.cim.family.Crypto
import app.cim.family.Db
import app.cim.family.OfflinePhotos
import app.cim.family.PhotoSearch
import app.cim.family.Prefs
import app.cim.family.R
import app.cim.family.Scanner
import app.cim.family.UploadWorker
import app.cim.family.QrScan
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

// -- thumbnails: decrypted once, kept in app-private storage -------------------
// They live in filesDir, not cacheDir: Android empties the cache dir under storage
// pressure, and the gallery shows its saved timeline from these at start (while the
// server, or the remote link, is still being reached). Capped at DISK_CAP, oldest
// first. preload() fills them ahead for the newest part of the timeline.
object ThumbCache {
    private const val DISK_CAP = 256L * 1024 * 1024
    /** The newest timeline entries whose thumbnails are kept ready for the next start. */
    const val PRELOAD = 1500
    private val mem = object : LruCache<String, Bitmap>(64 * 1024 * 1024) {
        override fun sizeOf(key: String, value: Bitmap): Int = value.byteCount
    }
    private val preloading = java.util.concurrent.atomic.AtomicBoolean(false)
    private val bg = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + Dispatchers.IO)
    @Volatile private var trimmedAt = 0L

    private fun name(path: String): String =
        MessageDigest.getInstance("SHA-1").digest(path.toByteArray()).joinToString("") { "%02x".format(it) } + ".jpg"
    private fun dir(ctx: Context): File = File(ctx.filesDir, "thumbs").also { it.mkdirs() }
    private fun file(ctx: Context, path: String): File {
        val n = name(path)
        val f = dir(ctx).resolve(n)
        if (!f.exists()) {
            // from before the move out of the cache dir
            val old = File(ctx.cacheDir, "thumbs").resolve(n)
            if (old.exists() && !old.renameTo(f)) runCatching { old.copyTo(f, overwrite = true); old.delete() }
        }
        return f
    }
    private fun store(ctx: Context, f: File, bytes: ByteArray) {
        try {
            val tmp = File(f.path + ".tmp")
            tmp.writeBytes(bytes)
            tmp.renameTo(f)
        } catch (e: Exception) { }
        trim(ctx)
    }
    suspend fun get(ctx: Context, api: Api, path: String, offline: Boolean = false): Bitmap? = withContext(Dispatchers.IO) {
        mem.get(path)?.let { return@withContext it }
        val f = file(ctx, path)
        val bytes = if (f.exists()) runCatching { f.readBytes() }.getOrNull() ?: return@withContext null
                    else if (offline) return@withContext null          // no server: only what is kept
                    else runCatching { api.thumb(path) }.getOrNull()?.also { store(ctx, f, it) } ?: return@withContext null
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.also { mem.put(path, it) }
    }
    /** @brief The kept thumbnail only, never the network (blocking; any thread but main). */
    fun cachedBlocking(ctx: Context, path: String): Bitmap? {
        mem.get(path)?.let { return it }
        val f = file(ctx, path)
        if (!f.exists()) return null
        val b = runCatching { f.readBytes() }.getOrNull() ?: return null
        return BitmapFactory.decodeByteArray(b, 0, b.size)
    }
    /** @brief True when this library path's thumbnail is on the phone (memory or disk). */
    fun hasCached(ctx: Context, path: String): Boolean = mem.get(path) != null || file(ctx, path).exists()

    /** @brief Fetch, in the background, the thumbnails of `items` not on the phone yet (one
     *  run at a time; stops at the first failure: the server went away). Over mobile data
     *  only when read-ahead over mobile data is on. */
    fun preload(ctx: Context, api: Api, items: List<Api.Item>) {
        val appCtx = ctx.applicationContext
        if (!Prefs.get(appCtx).cellularPrefetch && app.cim.family.media.isMetered(appCtx)) return
        if (!preloading.compareAndSet(false, true)) return
        val todo = items.asSequence().filter { !OfflinePhotos.isLocal(it) }.map { it.path }.distinct().take(PRELOAD).toList()
        bg.launch {
            try {
                for (path in todo) {
                    val f = file(appCtx, path)
                    if (f.exists()) continue
                    val b = try { api.thumb(path) } catch (e: Exception) { break }
                    store(appCtx, f, b)
                }
            } finally { preloading.set(false) }
        }
    }

    /** @brief Keep the kept thumbnails under DISK_CAP, oldest first (at most once a minute). */
    private fun trim(ctx: Context) {
        val now = System.currentTimeMillis()
        if (now - trimmedAt < 60_000L) return
        trimmedAt = now
        val files = dir(ctx).listFiles() ?: return
        var total = files.sumOf { it.length() }
        if (total <= DISK_CAP) return
        for (f in files.sortedBy { it.lastModified() }) {
            if (total <= DISK_CAP * 3 / 4) break
            total -= f.length(); f.delete()
        }
    }

    fun clear(ctx: Context) {
        mem.evictAll()
        dir(ctx).deleteRecursively()
        File(ctx.cacheDir, "thumbs").deleteRecursively()
        File(ctx.cacheDir, "media").deleteRecursively()
    }
}

// -- setup: paste the server's pairing code, hand over ours ------------------
@Composable
fun SetupScreen(prefs: Prefs, onPaired: () -> Unit) {
    var code by remember { mutableStateOf(app.cim.family.PendingPairing.code.value ?: "") }
    // opened from the server's QR link (cimfamily://pair?code=...): the code fills in
    val linked by app.cim.family.PendingPairing.code.collectAsState()
    LaunchedEffect(linked) { linked?.let { code = it; app.cim.family.PendingPairing.code.value = null } }
    var name by remember { mutableStateOf(prefs.deviceName) }
    var err by remember { mutableStateOf("") }
    var mine by remember { mutableStateOf<String?>(null) }
    // a quick-pairing QR (cimfamily://pair?s=...): the words, not the long code
    val quick = remember(code) { app.cim.family.PairLink.parse(code)?.takeIf { it.quick } }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text(stringResource(R.string.app_name), fontSize = 26.sp, fontWeight = FontWeight.Bold)
        Text(stringResource(R.string.setup_intro), color = Color.Gray)
        OutlinedTextField(name, { name = it.lowercase().replace(Regex("[^a-z0-9._-]"), "-") }, label = { Text(stringResource(R.string.setup_phone_name)) }, singleLine = true, modifier = Modifier.fillMaxWidth())
        Text(stringResource(R.string.setup_step1), color = Color.LightGray)
        // the server shows a QR on its screen: the phone's own camera app reads it (its QR
        // reader opens this app, or Scan here takes a picture with it); a screenshot works too
        val ctx = LocalContext.current
        if (quick != null) {
            QuickPairPanel(prefs.also { it.deviceName = name }, quick, onPaired = onPaired, onCancel = { code = "" })
            return@Column
        }
        ScanQrButtons({ txt ->
            code = if (app.cim.family.PairLink.parse(txt)?.quick == true) txt.trim() else (Crypto.extractPairingCode(txt) ?: txt.trim())
            err = ""
        }, { err = it })
        OutlinedTextField(code, { code = it }, label = { Text(stringResource(R.string.setup_code_label)) }, modifier = Modifier.fillMaxWidth(), minLines = 3)
        if (err.isNotEmpty()) Text(err, color = MaterialTheme.colorScheme.error)
        Button(onClick = {
            try { prefs.deviceName = name; prefs.applyPairing(code); name = prefs.deviceName; mine = prefs.myPairingCode(); err = "" }
            catch (e: Exception) { err = e.message ?: ctx.getString(R.string.setup_bad_code) }
        }, enabled = name.isNotEmpty() && code.isNotEmpty()) { Text(stringResource(R.string.setup_pair)) }
        val m = mine
        if (m != null) {
            BackHandler { mine = null }
            HorizontalDivider()
            Text(stringResource(R.string.setup_step2), color = Color.LightGray)
            Text(stringResource(R.string.setup_fingerprint, Crypto.fingerprint(prefs.publicKey)), fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            SelectionContainer { Text(m, fontFamily = FontFamily.Monospace, fontSize = 10.sp) }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = { ctx.startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, m), ctx.getString(R.string.settings_send_code))) }) { Text(stringResource(R.string.settings_share_code)) }
                Button(onClick = { onPaired() }) { Text(stringResource(R.string.common_done)) }
            }
        }
    }
}

/** @brief The Gallery tab: the server's photos and videos outside the libraries (family
 *  videos, phone backups), newest first. Backup folders are in Settings -> Backup. */
@Composable
fun GalleryTab(prefs: Prefs, api: Api, galleryOn: Boolean, openSettings: () -> Unit, onOpen: (Api.Item) -> Unit) {
    val ctx = LocalContext.current
    // a phone item opens in the system viewer; library items in ours
    val open: (Api.Item) -> Unit = { item ->
        if (OfflinePhotos.isLocal(item)) {
            runCatching { ctx.startActivity(UploadWorker.viewIntent(OfflinePhotos.localUri(item), if (item.video) "video/*" else "image/*")) }
        } else onOpen(item)
    }
    if (galleryOn) { TimelineScreen(api, open, prefs); return }
    Column(Modifier.fillMaxSize().padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text(stringResource(R.string.gallery_not_allowed), color = Color.LightGray)
        OutlinedButton(onClick = openSettings) { Text(stringResource(R.string.gallery_open_backup)) }
    }
}

/** @brief Not a photo or a video: songs and books the gallery leaves to the Library tab
 *  (an older server, or a saved copy from before the server filtered them, still lists them). */
private val LIBRARY_EXTS = setOf("mp3", "flac", "m4a", "ogg", "oga", "opus", "wav", "aac", "wma", "aiff", "aif",
    "epub", "mobi", "azw", "azw3", "fb2", "cbz", "cbr", "cb7", "lrc", "cue")
fun isGalleryItem(item: Api.Item): Boolean = item.path.substringAfterLast('.', "").lowercase() !in LIBRARY_EXTS

// -- timeline: the server's library, newest first, grouped by day ------------
@Composable
fun TimelineScreen(api: Api, onOpen: (Api.Item) -> Unit, prefs: Prefs? = null) {
    val ctx = LocalContext.current
    // search: the server's semantic search, else the on-device index
    var query by remember { mutableStateOf("") }
    var results by remember { mutableStateOf<List<Api.Item>?>(null) }
    var searchNote by remember { mutableStateOf("") }
    var searching by remember { mutableStateOf(false) }
    // what the server sent this session, and the saved copy from last time: the saved copy
    // shows at once (no spinner while the server is reached), and fresh pages replace it
    // as they come; its older part stays below them until the fresh pages get there
    var fresh by remember { mutableStateOf<List<Api.Item>>(emptyList()) }
    var saved by remember { mutableStateOf<List<Api.Item>>(emptyList()) }
    var total by remember { mutableStateOf(0) }
    val items = remember(fresh, saved) {
        if (saved.isEmpty()) fresh else {
            val seen = fresh.mapTo(HashSet()) { it.path }
            val lastT = fresh.lastOrNull()?.t ?: Double.MAX_VALUE
            fresh + saved.filter { it.path !in seen && it.t <= lastT }
        }
    }
    var err by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }
    // offline: the server didn't answer; show cached thumbnails + the phone's own media
    var offline by remember { mutableStateOf(false) }
    var attempt by remember { mutableStateOf(0) }
    val scope = rememberCoroutineScope()
    fun goOffline(why: String) {
        offline = true; err = why
        scope.launch {
            saved = withContext(Dispatchers.IO) { OfflinePhotos.offlineItems(ctx, hasMediaPermission(ctx)).filter(::isGalleryItem) }
            fresh = emptyList(); total = saved.size
        }
    }
    fun loadMore() {
        if (offline || loading || (fresh.isNotEmpty() && fresh.size >= total)) return
        loading = true
        scope.launch {
            try {
                val (page, n) = withContext(Dispatchers.IO) { api.timeline(fresh.size, 300) }
                fresh = fresh + page.filter(::isGalleryItem); total = n; err = ""
                if (fresh.size >= n || page.isEmpty()) saved = emptyList()     // the server's list is all here
                val snap = items
                withContext(Dispatchers.IO) { OfflinePhotos.save(ctx, snap, n) }
                // the next start shows the saved timeline with its pictures, even before
                // the server (or the remote link) answers
                ThumbCache.preload(ctx, api, fresh)
            } catch (e: Exception) {
                val msg = e.message ?: e.toString()
                if (fresh.isEmpty()) goOffline(msg) else err = msg
            } finally { loading = false }
        }
    }
    // the saved copy first, then the server
    LaunchedEffect(Unit) {
        if (fresh.isEmpty() && saved.isEmpty()) {
            val c = withContext(Dispatchers.IO) { OfflinePhotos.cached(ctx).filter(::isGalleryItem) }
            if (fresh.isEmpty() && !offline) saved = c
        }
    }
    LaunchedEffect(attempt) { loadMore() }
    val fmt = remember { SimpleDateFormat("EEEE, d MMMM yyyy", Locale.getDefault()) }
    val groups = remember(items) { items.groupBy { fmt.format(Date((it.t * 1000).toLong())) } }
    val scopeS = rememberCoroutineScope()
    fun runSearch() {
        val p = prefs ?: return
        val q = query.trim()
        if (q.isEmpty()) { results = null; searchNote = ""; return }
        searching = true
        scopeS.launch {
            try {
                val r = withContext(Dispatchers.IO) { PhotoSearch.search(ctx, p, q, preferPhone = offline) }
                results = r.items
                searchNote = ctx.resources.getQuantityString(
                    if (r.source == "phone") R.plurals.photos_matches_phone else R.plurals.photos_matches_server, r.items.size, r.items.size)
            } catch (e: Exception) { results = emptyList(); searchNote = e.message ?: e.toString() }
            finally { searching = false }
        }
    }
    Column {
        if (prefs != null) {
            Row(Modifier.fillMaxWidth().padding(8.dp, 4.dp), verticalAlignment = Alignment.CenterVertically) {
                OutlinedTextField(query, { query = it; if (it.isEmpty()) { results = null; searchNote = "" } },
                    label = { Text(stringResource(R.string.photos_search)) }, singleLine = true, modifier = Modifier.weight(1f),
                    keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(imeAction = androidx.compose.ui.text.input.ImeAction.Search),
                    keyboardActions = androidx.compose.foundation.text.KeyboardActions(onSearch = { runSearch() }))
                if (searching) CircularProgressIndicator(Modifier.padding(start = 8.dp).size(20.dp))
            }
            if (searchNote.isNotEmpty()) Text(searchNote, Modifier.padding(horizontal = 10.dp), color = Color.Gray, fontSize = 12.sp)
        }
        val res = results
        if (res != null) {
            LazyVerticalGrid(GridCells.Adaptive(110.dp), Modifier.fillMaxSize(), horizontalArrangement = Arrangement.spacedBy(2.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                items(res, key = { "s:" + it.path }) { it -> Tile(api, it, offline) { onOpen(it) } }
            }
            return@Column
        }
        if (offline) {
            Row(Modifier.fillMaxWidth().padding(8.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(stringResource(R.string.photos_offline), fontWeight = FontWeight.SemiBold)
                    Text(stringResource(R.string.photos_offline_detail, err), color = Color.Gray, fontSize = 12.sp)
                }
                OutlinedButton(onClick = { offline = false; err = ""; fresh = emptyList(); saved = emptyList(); total = 0; attempt++ }) { Text(stringResource(R.string.common_retry)) }
            }
        } else if (err.isNotEmpty()) Text(err, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(8.dp))
        else if (fresh.isEmpty() && saved.isNotEmpty() && loading)
            Row(Modifier.fillMaxWidth().padding(8.dp, 2.dp), verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(Modifier.size(12.dp), strokeWidth = 2.dp)
                Text(stringResource(R.string.photos_saved_copy), Modifier.padding(start = 8.dp), color = Color.Gray, fontSize = 12.sp)
            }
        LazyVerticalGrid(GridCells.Adaptive(110.dp), Modifier.fillMaxSize(), horizontalArrangement = Arrangement.spacedBy(2.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            groups.forEach { (day, its) ->
                item(span = { GridItemSpan(maxLineSpan) }) { Text(day, Modifier.padding(10.dp, 12.dp, 10.dp, 4.dp), fontWeight = FontWeight.SemiBold) }
                items(its, key = { it.path }) { it ->
                    Tile(api, it, offline) { onOpen(it) }
                }
            }
            item(span = { GridItemSpan(maxLineSpan) }) {
                LaunchedEffect(items.size) { loadMore() }
                Box(Modifier.fillMaxWidth().height(48.dp), contentAlignment = Alignment.Center) {
                    if (loading) CircularProgressIndicator(Modifier.size(24.dp))
                    else if (items.isEmpty()) Text(if (offline) stringResource(R.string.photos_nothing_offline) else stringResource(R.string.photos_nothing), color = Color.Gray)
                }
            }
        }
    }
}

@Composable
fun Tile(api: Api, item: Api.Item, offline: Boolean = false, onClick: () -> Unit) {
    val ctx = LocalContext.current
    val bmp by produceState<Bitmap?>(null, item.path) {
        value = if (OfflinePhotos.isLocal(item)) withContext(Dispatchers.IO) { OfflinePhotos.localThumb(ctx, item) }
                else ThumbCache.get(ctx, api, item.path, offline)
    }
    Box(Modifier.aspectRatio(1f).background(TileBg).clickable(onClick = onClick)) {
        val b = bmp
        if (b != null) Image(b.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        if (item.video) Icon(Icons.Default.PlayCircle, null, Modifier.align(Alignment.TopEnd).padding(4.dp).size(20.dp), tint = Color.White)
        if (OfflinePhotos.isLocal(item)) Icon(Icons.Default.PhoneAndroid, stringResource(R.string.photos_on_phone), Modifier.align(Alignment.BottomEnd).padding(4.dp).size(16.dp), tint = Color.White)
    }
}

// -- viewer: images inline; videos in the in-app player (v2) or the system one (v1)
@Composable
fun ViewerScreen(api: Api, item: Api.Item, onBack: () -> Unit) {
    val ctx = LocalContext.current
    BackHandler { onBack() }                       // system back = close the viewer, not the app
    var bmp by remember { mutableStateOf<Bitmap?>(null) }
    var err by remember { mutableStateOf("") }
    LaunchedEffect(item.path) {
        withContext(Dispatchers.IO) {
            try {
                val dir = File(ctx.cacheDir, "media").also { it.mkdirs() }
                val f = File(dir, MessageDigest.getInstance("SHA-1").digest(item.path.toByteArray()).joinToString("") { "%02x".format(it) } + "." + item.path.substringAfterLast('.', "bin"))
                val mime = if (f.exists()) null else api.media(item.path, f)
                if (item.video) {
                    val uri = FileProvider.getUriForFile(ctx, "app.cim.family.files", f)
                    ctx.startActivity(UploadWorker.viewIntent(uri, mime ?: "video/*"))
                } else {
                    bmp = BitmapFactory.decodeFile(f.path) ?: ThumbCache.get(ctx, api, item.path)
                    if (bmp == null) err = ctx.getString(R.string.photos_cannot_decode)
                }
            } catch (e: Exception) {
                // offline: show the cached thumbnail rather than an error
                bmp = ThumbCache.get(ctx, api, item.path, offline = true)
                if (bmp == null) err = e.message ?: e.toString()
            }
        }
    }
    Box(Modifier.fillMaxSize().background(Color.Black)) {
        val b = bmp
        if (b != null) Image(b.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Fit)
        if (b == null && err.isEmpty()) CircularProgressIndicator(Modifier.align(Alignment.Center))
        if (err.isNotEmpty()) Text(err, Modifier.align(Alignment.Center).padding(24.dp), color = Color.White)
        IconButton(onClick = onBack, modifier = Modifier.align(Alignment.TopStart).padding(8.dp)) { Icon(Icons.Default.ArrowBack, stringResource(R.string.common_back), tint = Color.White) }
        Text(item.path, Modifier.align(Alignment.BottomStart).padding(12.dp), color = Color.LightGray, fontSize = 11.sp)
    }
}

// -- backup folders: per bucket, off / keep / upload & purge -----------------
@Composable
fun FoldersScreen(prefs: Prefs, db: Db) {
    val ctx = LocalContext.current
    var buckets by remember { mutableStateOf<List<Bucket>>(emptyList()) }
    var policies by remember { mutableStateOf(db.policies()) }
    var granted by remember { mutableStateOf(hasMediaPermission(ctx)) }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { granted = hasMediaPermission(ctx) }
    LaunchedEffect(granted) { if (granted) buckets = withContext(Dispatchers.IO) { Scanner.buckets(ctx, db, prefs.uploadVideos) } }
    if (!granted) {
        Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text(stringResource(R.string.photos_permission))
            Button(onClick = { ask.launch(mediaPermissions()) }) { Text(stringResource(R.string.photos_allow)) }
        }
        return
    }
    LazyColumn(Modifier.fillMaxSize()) {
        item {
            Text(stringResource(R.string.folders_title), Modifier.padding(16.dp, 16.dp, 16.dp, 4.dp), fontSize = 20.sp, fontWeight = FontWeight.Bold)
            Text(stringResource(R.string.folders_help),
                Modifier.padding(16.dp, 0.dp, 16.dp, 8.dp), color = Color.Gray, fontSize = 13.sp)
        }
        items(buckets, key = { it.id }) { b ->
            val pol = policies[b.id] ?: "off"
            Column(Modifier.fillMaxWidth().padding(16.dp, 8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(b.name, fontWeight = FontWeight.SemiBold)
                        Text(stringResource(R.string.folders_counts, b.count, b.uploaded), color = Color.Gray, fontSize = 12.sp)
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(top = 4.dp)) {
                    for ((v, label) in listOf("off" to stringResource(R.string.folders_off), "keep" to stringResource(R.string.folders_keep), "purge" to stringResource(R.string.folders_purge))) {
                        FilterChip(selected = pol == v, onClick = { db.setPolicy(b.id, b.name, v); policies = db.policies(); UploadWorker.runNow(ctx) }, label = { Text(label) })
                    }
                }
            }
            HorizontalDivider(color = Color(0xFF26262E))
        }
    }
}

fun mediaPermissions(): Array<String> = when {
    Build.VERSION.SDK_INT >= 33 -> arrayOf(Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO,
                                           Manifest.permission.ACCESS_MEDIA_LOCATION)
    Build.VERSION.SDK_INT >= 29 -> arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE, Manifest.permission.ACCESS_MEDIA_LOCATION)
    else -> arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE)
}

fun hasMediaPermission(ctx: Context): Boolean = mediaPermissions().all {
    ContextCompat.checkSelfPermission(ctx, it) == PackageManager.PERMISSION_GRANTED
}