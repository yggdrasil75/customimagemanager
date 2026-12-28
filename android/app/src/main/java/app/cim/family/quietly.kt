package app.cim.family

import android.os.Process

/** @brief Run a worker's blocking [block] at background thread priority, so hashing, sealing
 *  and indexing leave the processor to the screens. */
inline fun <T> quietly(block: () -> T): T {
    val was = Process.getThreadPriority(Process.myTid())
    Process.setThreadPriority(Process.THREAD_PRIORITY_BACKGROUND)
    try { return block() } finally { Process.setThreadPriority(was) }
}
