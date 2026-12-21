package app.reelsift

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LinkTest {
    @Test fun fullLink() {
        val s = Link.parse("http://192.168.1.20:8770/?k=AbC123xyz")!!
        assertEquals(Server("192.168.1.20", 8770, "AbC123xyz"), s)
        assertEquals("http://192.168.1.20:8770/?k=AbC123xyz", s.url)
    }

    @Test fun addressAndTypedKey() {
        assertEquals(Server("192.168.1.20", 8770, "AbC123xyz"), Link.parse("192.168.1.20", "AbC123xyz"))
        assertEquals(Server("my-pc.local", 8771, "AbC123xyz"), Link.parse(" my-pc.local:8771 ", " AbC123xyz "))
    }

    @Test fun keyInLinkWinsOverTyped() {
        assertEquals("fromLink1", Link.parse("http://10.0.0.5:8770/m?k=fromLink1", "typedKey9")!!.key)
    }

    @Test fun appLink() {
        val s = Link.parse("reelsift://connect?url=http%3A%2F%2F10.0.0.5%3A8770%2F%3Fk%3DAbC123xyz")!!
        assertEquals(Server("10.0.0.5", 8770, "AbC123xyz"), s)
    }

    @Test fun rejectsJunk() {
        assertNull(Link.parse(""))
        assertNull(Link.parse("192.168.1.20"))                       // no key
        assertNull(Link.parse("192.168.1.20", "bad key!"))           // not a key
        assertNull(Link.parse("ftp://192.168.1.20/?k=AbC123xyz"))
    }

    @Test fun neighbours() {
        val n = Link.neighbours("192.168.1.52")
        assertEquals(253, n.size)
        assertEquals("192.168.1.1", n.first())
        assertEquals(false, n.contains("192.168.1.52"))
        assertEquals(emptyList<String>(), Link.neighbours("not an ip"))
    }

    @Test fun hello() {
        assertEquals("DESKTOP-1" to "1.0.0", Link.hello("""{"app": "reelsift", "version": "1.0.0", "name": "DESKTOP-1"}"""))
        assertNull(Link.hello("""{"app": "something-else"}"""))
    }

    @Test fun mediaFolder() {
        assertEquals("DCIM/Camera/", Link.mediaFolder("DCIM/Camera/"))
        assertEquals("DCIM/Camera/", Link.mediaFolder("/storage/emulated/0/DCIM/Camera/a.jpg"))
        assertEquals("DCIM/", Link.mediaFolder("/storage/1A2B-3C4D/DCIM/a.jpg"))
        assertEquals("Pictures/Pictures/", Link.mediaFolder("Pictures/../Pictures"))   // ".." is dropped, never followed
        assertEquals("", Link.mediaFolder(null))
    }

    @Test fun onlyChosenFolders() {
        val f = listOf("DCIM", "Pictures", "Android/media/com.whatsapp/WhatsApp/Media")
        assertTrue(Link.inFolders("DCIM/Camera/a.jpg", f))
        assertTrue(Link.inFolders("dcim/a.jpg", f))
        assertTrue(Link.inFolders("Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Video/x.mp4", f))
        assertFalse(Link.inFolders("Documents/Vault/Attachments/a.jpg", f))   // notes apps: never
        assertFalse(Link.inFolders("DCIMX/a.jpg", f))                        // a prefix is not a folder
        assertFalse(Link.inFolders("a.png", f))
    }
}
