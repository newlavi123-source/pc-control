package com.pccontrol.remote;

import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import java.security.KeyStore;
import java.util.HashMap;
import java.util.Map;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/** Credentials are encrypted with a non-exportable Android Keystore key. */
public final class PcSecureStore implements PcConn.Store {
    private static final String ALIAS = "pc_control.credentials.v1";
    private static final String PREFIX = "keystore:v1:";
    private final SharedPreferences prefs;
    private final Map<String, String> temporary = new HashMap<>();

    public PcSecureStore(SharedPreferences prefs) { this.prefs = prefs; }

    private boolean secret(String key) {
        return PcConn.K_TOKEN.equals(key) || PcConn.K_ROUTE_KEY.equals(key);
    }

    private SecretKey key() throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        if (store.containsAlias(ALIAS)) return (SecretKey) store.getKey(ALIAS, null);
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        generator.init(new KeyGenParameterSpec.Builder(ALIAS,
                KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setRandomizedEncryptionRequired(true).build());
        return generator.generateKey();
    }

    @Override public synchronized String get(String name) {
        if (temporary.containsKey(name)) return temporary.get(name);
        String value = prefs.getString(name, null);
        if (!secret(name) || value == null) return value;
        if (!value.startsWith(PREFIX)) {
            put(name, value); // Migrate old preferences without changing the credential.
            return value;
        }
        try {
            String[] parts = value.substring(PREFIX.length()).split(":", -1);
            if (parts.length != 2) throw new IllegalArgumentException("Invalid credential envelope");
            byte[] iv = Base64.decode(parts[0], Base64.NO_WRAP);
            if (iv.length != 12) throw new IllegalArgumentException("Invalid nonce");
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key(), new GCMParameterSpec(128, iv));
            cipher.updateAAD(name.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            return new String(cipher.doFinal(Base64.decode(parts[1], Base64.NO_WRAP)), java.nio.charset.StandardCharsets.UTF_8);
        } catch (Exception unavailable) {
            // Restored data without its keystore key must be paired again.
            prefs.edit().remove(name).commit();
            return null;
        }
    }

    @Override public synchronized void put(String name, String value) {
        if (!secret(name)) { prefs.edit().putString(name, value).apply(); return; }
        try {
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, key());
            cipher.updateAAD(name.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            String envelope = PREFIX + Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP) + ":"
                    + Base64.encodeToString(cipher.doFinal(value.getBytes(java.nio.charset.StandardCharsets.UTF_8)), Base64.NO_WRAP);
            if (!prefs.edit().putString(name, envelope).commit()) throw new IllegalStateException("Storage unavailable");
            temporary.remove(name);
        } catch (Exception unavailable) {
            // Keep this session usable without ever falling back to plaintext persistence.
            temporary.put(name, value);
            prefs.edit().remove(name).commit();
        }
    }

    @Override public synchronized void remove(String name) {
        temporary.remove(name);
        prefs.edit().remove(name).commit();
    }
}
