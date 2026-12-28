package app.cim.family

import java.io.InterruptedIOException
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

/** @brief What a request is for, most urgent first: a screen, a video, music, or something
 *  nobody waits for (backup, downloads, read-ahead). The server orders its jobs by it too. */
enum class Use { SCREEN, VIDEO, MUSIC, BACKGROUND }

/**
 * @brief The phone has one way to its server: a request lets the more urgent ones go first,
 * up to a limit, so opening a page never waits for a song and a song never for the backup.
 */
object ScreenFirst {
    /** A screen is many small requests: the connection stays its own this long after one. */
    private const val HOLD_MS = 1_000L
    /** The longest a background request waits to start, and a slice of an upload to go out. */
    const val CALL_WAIT_MS = 30_000L
    const val SLICE_WAIT_MS = 5_000L
    /** The longest a player waits: less than it has buffered. */
    const val PLAYER_WAIT_MS = 2_000L
    /** Somebody uses the app this long after the last touch. */
    private const val ACTIVE_MS = 60_000L

    private val lock = ReentrantLock()
    private val changed = lock.newCondition()
    private val open = IntArray(Use.entries.size)
    private val until = LongArray(Use.entries.size)
    @Volatile private var touched = -ACTIVE_MS

    private fun now() = System.nanoTime() / 1_000_000L

    /** @brief The app was opened or touched. */
    fun touch() { touched = now() }

    /** @brief The X-CIM-Use header of a request: a screen nobody touches is "idle". */
    fun header(use: Use): String = when (use) {
        Use.SCREEN -> if (now() - touched < ACTIVE_MS) "active" else "idle"
        else -> use.name.lowercase()
    }

    fun begin(use: Use) = lock.withLock { open[use.ordinal]++; Unit }

    fun end(use: Use) = lock.withLock {
        val i = use.ordinal
        open[i] = maxOf(0, open[i] - 1)
        until[i] = now() + HOLD_MS
        changed.signalAll()
    }

    /** @brief Wait while something more urgent than [use] has the connection, [maxMs] at most.
     *  @throws InterruptedIOException when the waiting thread is stopped. */
    fun await(use: Use, maxMs: Long) = lock.withLock {
        val giveUp = now() + maxMs
        while (true) {
            val t = now()
            val busy = (0 until use.ordinal).maxOfOrNull { if (open[it] > 0) maxMs else until[it] - t } ?: 0L
            val left = minOf(giveUp - t, busy)
            if (left <= 0) break
            try { changed.await(left, TimeUnit.MILLISECONDS) }
            catch (e: InterruptedException) { throw InterruptedIOException("stopped") }
        }
    }
}
