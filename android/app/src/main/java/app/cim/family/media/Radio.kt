package app.cim.family.media

import android.content.Context
import app.cim.family.ApiV2
import app.cim.family.Prefs
import app.cim.family.R
import app.cim.family.Song
import app.cim.family.Use
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONObject

/**
 * @brief The server's music radio (modules/music: radio/next, radio/played,
 * radio/status). A round is an ordered list of songs; the service appends the
 * next round when fewer than 3 tracks are left and reports each track that was
 * really listened to. Calls here block: run them off the main thread.
 */
object Radio {
    data class State(val loading: Boolean = false, val error: String = "", val round: Int = 0,
                     val tracks: Int = 0, val hours: Double = 0.0)

    private val st = MutableStateFlow(State())
    val state: StateFlow<State> get() = st

    /** @brief POST music/radio/next -> the next round's songs (throws the server's error). */
    fun nextRound(ctx: Context): List<Song> {
        st.value = st.value.copy(loading = true, error = "")
        try {
            val j = ApiV2(Prefs.get(ctx)).postJson("music/radio/next", JSONObject())
            val songs = Song.list(j)
            val info = j.optJSONObject("info") ?: JSONObject()
            st.value = State(false, if (songs.isEmpty()) ctx.getString(R.string.radio_no_tracks) else "",
                info.optInt("round", st.value.round + 1), info.optInt("tracks", songs.size), info.optDouble("hours", 0.0))
            return songs
        } catch (e: Exception) {
            st.value = st.value.copy(loading = false, error = e.message ?: e.toString())
            throw e
        }
    }

    /** @brief Where a resume continues: the round, its songs, and the index into them and
     *  the offset in that track the listener last reached (radio/position). */
    data class Resume(val round: Int, val songs: List<Song>, val index: Int, val positionMs: Long)

    /** @brief GET music/radio/status -> the current round and where it was left. */
    fun status(ctx: Context): Resume {
        val j = ApiV2(Prefs.get(ctx)).getJson("music/radio/status")
        val songs = Song.list(j)
        val pos = j.optJSONObject("position") ?: JSONObject()
        val i = pos.optInt("index", 0)
        return if (i in songs.indices) Resume(j.optInt("round", 0), songs, i, pos.optLong("ms", 0L).coerceAtLeast(0L))
        else Resume(j.optInt("round", 0), songs, 0, 0L)
    }

    /** @brief POST music/radio/position: the listener is at [positionMs] into [rel]. */
    fun position(ctx: Context, rel: String, positionMs: Long) {
        ApiV2(Prefs.get(ctx), use = Use.BACKGROUND).postJson("music/radio/position",
            JSONObject().put("rel_path", rel).put("position_ms", positionMs.coerceAtLeast(0L)))
    }

    /** @brief POST music/radio/played: this track counts as played (radio spacing). */
    fun played(ctx: Context, rel: String) {
        ApiV2(Prefs.get(ctx), use = Use.BACKGROUND).postJson("music/radio/played", JSONObject().put("rel_path", rel))
    }

    fun setError(msg: String) { st.value = st.value.copy(loading = false, error = msg) }
    fun clearError() { st.value = st.value.copy(error = "") }
}