package io.github.mohammed_w_mosabeh.sayl.helper.phone

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import io.github.mohammed_w_mosabeh.sayl.helper.core.Identity
import java.math.BigInteger
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.cert.X509Certificate
import java.security.spec.ECGenParameterSpec
import java.util.Calendar
import java.util.GregorianCalendar
import javax.security.auth.x500.X500Principal

/** This phone's key, made in the Android keystore and never readable, not even by this app. */
object Keys {
    private const val STORE = "AndroidKeyStore"
    private const val ALIAS = "sayl-phone"

    @Synchronized
    fun identity(): Identity {
        val store = KeyStore.getInstance(STORE).apply { load(null) }
        if (!store.containsAlias(ALIAS)) create()
        return Identity(
            store.getKey(ALIAS, null) as PrivateKey,
            store.getCertificate(ALIAS) as X509Certificate,
        )
    }

    private fun create() {
        val spec = KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_SIGN)
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            // TLS hashes the handshake itself and asks for a bare signature.
            .setDigests(KeyProperties.DIGEST_SHA256, KeyProperties.DIGEST_NONE)
            .setCertificateSubject(X500Principal("CN=Sayl Helper"))
            .setCertificateSerialNumber(BigInteger.ONE)
            .setCertificateNotBefore(GregorianCalendar(2020, Calendar.JANUARY, 1).time)
            .setCertificateNotAfter(GregorianCalendar(2060, Calendar.JANUARY, 1).time)
            .build()
        KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, STORE).run {
            initialize(spec)
            generateKeyPair()
        }
    }
}
