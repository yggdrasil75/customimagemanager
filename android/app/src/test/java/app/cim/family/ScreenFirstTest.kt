package app.cim.family

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Who gets the phone's connection (screenfirst.kt): a screen, a video, music, then the rest. */
class ScreenFirstTest {
    private fun waited(use: Use, maxMs: Long): Long {
        val t = System.nanoTime()
        ScreenFirst.await(use, maxMs)
        return (System.nanoTime() - t) / 1_000_000L
    }

    @Test fun eachWaitsForWhatIsMoreUrgentAndALittleAfterIt() {
        Thread.sleep(1_100)
        ScreenFirst.begin(Use.VIDEO)
        assertTrue(waited(Use.SCREEN, 5_000) < 100)
        assertTrue(waited(Use.VIDEO, 5_000) < 100)
        assertTrue(waited(Use.MUSIC, 200) in 190..900)
        Thread { Thread.sleep(200); ScreenFirst.end(Use.VIDEO) }.start()
        val ms = waited(Use.BACKGROUND, 10_000)
        assertTrue("$ms", ms in 1_100..4_000)
        assertTrue(waited(Use.BACKGROUND, 10_000) < 100)
    }

    @Test fun aStoppedWorkerStopsWaiting() {
        ScreenFirst.begin(Use.SCREEN)
        var stopped = false
        val t = Thread { try { ScreenFirst.await(Use.BACKGROUND, 20_000) } catch (e: java.io.IOException) { stopped = true } }
        t.start(); Thread.sleep(100); t.interrupt(); t.join(2_000)
        ScreenFirst.end(Use.SCREEN)
        assertTrue(stopped)
    }

    @Test fun anUntouchedScreenIsIdle() {
        assertEquals("idle", ScreenFirst.header(Use.SCREEN))
        ScreenFirst.touch()
        assertEquals("active", ScreenFirst.header(Use.SCREEN))
        assertEquals("video", ScreenFirst.header(Use.VIDEO))
        assertEquals("background", ScreenFirst.header(Use.BACKGROUND))
    }
}
