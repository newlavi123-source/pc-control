package com.pccontrol.relay;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.util.ArrayList;
import java.util.Enumeration;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * Pure Java Wake-on-LAN Magic Packet builder and UDP broadcaster.
 * Has zero Android framework dependencies so it is directly unit-testable on desktop JVM.
 */
public final class WolSender {

    public static final class WakeResult {
        public final boolean ok;
        public final int packetsSent;
        public final List<String> targets;
        public final String error;

        public WakeResult(boolean ok, int packetsSent, List<String> targets, String error) {
            this.ok = ok;
            this.packetsSent = packetsSent;
            this.targets = targets;
            this.error = error == null ? "" : error;
        }
    }

    private WolSender() {}

    /** Parse a MAC string (AA-BB-CC-DD-EE-FF, AA:BB:..., AABBCCDDEEFF) into 6 bytes or throw. */
    public static byte[] parseMac(String mac) {
        if (mac == null) throw new IllegalArgumentException("MAC address is empty");
        String clean = mac.replace(":", "").replace("-", "").replace(".", "").replace(" ", "").trim();
        if (clean.length() != 12) {
            throw new IllegalArgumentException("MAC address must contain 12 hex digits");
        }
        byte[] out = new byte[6];
        for (int i = 0; i < 6; i++) {
            int hi = Character.digit(clean.charAt(i * 2), 16);
            int lo = Character.digit(clean.charAt(i * 2 + 1), 16);
            if (hi < 0 || lo < 0) {
                throw new IllegalArgumentException("Invalid hex digit in MAC address");
            }
            out[i] = (byte) ((hi << 4) | lo);
        }
        return out;
    }

    /** Normalize a valid MAC address into AA-BB-CC-DD-EE-FF format. */
    public static String normalizeMac(String mac) {
        byte[] b = parseMac(mac);
        StringBuilder sb = new StringBuilder(17);
        for (int i = 0; i < 6; i++) {
            if (i > 0) sb.append('-');
            sb.append(String.format(Locale.US, "%02X", b[i] & 0xFF));
        }
        return sb.toString();
    }

    /** Build a standard 102-byte Wake-on-LAN Magic Packet (6x 0xFF + 16x MAC). */
    public static byte[] buildMagicPacket(String mac) {
        byte[] hw = parseMac(mac);
        byte[] pkt = new byte[6 + 16 * 6];
        for (int i = 0; i < 6; i++) pkt[i] = (byte) 0xFF;
        for (int rep = 0; rep < 16; rep++) {
            System.arraycopy(hw, 0, pkt, 6 + rep * 6, 6);
        }
        return pkt;
    }

    /** Collect broadcast and direct targets from active local interfaces plus optional PC LAN IP. */
    public static List<String> collectTargets(String pcLanIp) {
        Set<String> targets = new LinkedHashSet<>();
        targets.add("255.255.255.255");

        if (pcLanIp != null) {
            String trimmed = pcLanIp.trim();
            String[] parts = trimmed.split("\\.");
            if (parts.length == 4) {
                boolean valid = true;
                for (String p : parts) {
                    try {
                        int v = Integer.parseInt(p);
                        if (v < 0 || v > 255) valid = false;
                    } catch (NumberFormatException e) {
                        valid = false;
                    }
                }
                if (valid && !trimmed.startsWith("127.")) {
                    targets.add(parts[0] + "." + parts[1] + "." + parts[2] + ".255");
                    targets.add(trimmed);
                }
            }
        }

        try {
            Enumeration<NetworkInterface> ifaces = NetworkInterface.getNetworkInterfaces();
            while (ifaces != null && ifaces.hasMoreElements()) {
                NetworkInterface nif = ifaces.nextElement();
                try {
                    if (!nif.isUp() || nif.isLoopback()) continue;
                    for (InterfaceAddress ia : nif.getInterfaceAddresses()) {
                        InetAddress bcast = ia.getBroadcast();
                        if (bcast instanceof Inet4Address) {
                            String host = bcast.getHostAddress();
                            if (host != null && !host.startsWith("127.")) {
                                targets.add(host);
                            }
                        }
                    }
                } catch (Exception ignored) {}
            }
        } catch (Exception ignored) {}

        targets.add("192.168.0.255");
        targets.add("192.168.1.255");
        return new ArrayList<>(targets);
    }

    /** Send Magic Packet bursts on UDP ports 9 and 7 to all collected targets. */
    public static WakeResult send(String mac, String pcLanIp) {
        return sendToTargets(mac, collectTargets(pcLanIp), new int[]{9, 7}, 3);
    }

    /** Send Magic Packet bursts to explicit targets and UDP ports (also used by JVM unit tests). */
    public static WakeResult sendToTargets(String mac, List<String> targets, int[] ports, int bursts) {
        byte[] packet;
        try {
            packet = buildMagicPacket(mac);
        } catch (IllegalArgumentException e) {
            return new WakeResult(false, 0, targets, e.getMessage());
        }
        int sent = 0;
        String lastErr = "";
        try (DatagramSocket sock = new DatagramSocket()) {
            sock.setBroadcast(true);
            for (int b = 0; b < bursts; b++) {
                for (String target : targets) {
                    InetAddress addr;
                    try {
                        addr = InetAddress.getByName(target);
                    } catch (Exception e) {
                        lastErr = e.getMessage();
                        continue;
                    }
                    for (int port : ports) {
                        try {
                            DatagramPacket dp = new DatagramPacket(packet, packet.length, addr, port);
                            sock.send(dp);
                            sent++;
                        } catch (Exception e) {
                            lastErr = e.getMessage();
                        }
                    }
                }
                if (b + 1 < bursts) {
                    try { Thread.sleep(40); } catch (InterruptedException ie) { Thread.currentThread().interrupt(); break; }
                }
            }
        } catch (Exception e) {
            return new WakeResult(false, sent, targets, e.getMessage());
        }
        return new WakeResult(sent > 0, sent, targets, sent > 0 ? "" : lastErr);
    }

    /** Detect active Wi-Fi/LAN IPv4 and Tailscale IPv4 (100.64.0.0/10) on this device. */
    public static String[] detectLocalIps() {
        String wifiIp = "";
        String tsIp = "";
        try {
            Enumeration<NetworkInterface> ifaces = NetworkInterface.getNetworkInterfaces();
            while (ifaces != null && ifaces.hasMoreElements()) {
                NetworkInterface nif = ifaces.nextElement();
                try {
                    if (!nif.isUp() || nif.isLoopback()) continue;
                    String name = (nif.getName() == null ? "" : nif.getName()).toLowerCase(Locale.US);
                    Enumeration<InetAddress> addrs = nif.getInetAddresses();
                    while (addrs.hasMoreElements()) {
                        InetAddress addr = addrs.nextElement();
                        if (!(addr instanceof Inet4Address) || addr.isLoopbackAddress() || addr.isLinkLocalAddress()) {
                            continue;
                        }
                        byte[] raw = addr.getAddress();
                        int b0 = raw[0] & 0xFF;
                        int b1 = raw[1] & 0xFF;
                        String ip = addr.getHostAddress();
                        if (b0 == 100 && b1 >= 64 && b1 <= 127) {
                            if (tsIp.isEmpty() || name.contains("tun") || name.contains("tailscale")) {
                                tsIp = ip;
                            }
                        } else if (addr.isSiteLocalAddress()) {
                            if (wifiIp.isEmpty() || name.startsWith("wlan") || name.startsWith("eth")) {
                                wifiIp = ip;
                            }
                        }
                    }
                } catch (Exception ignored) {}
            }
        } catch (Exception ignored) {}
        return new String[]{wifiIp, tsIp};
    }
}
