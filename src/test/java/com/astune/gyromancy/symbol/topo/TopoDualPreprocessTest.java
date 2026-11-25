package com.astune.gyromancy.symbol.topo;

import java.security.MessageDigest;
import java.util.HexFormat;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;

class TopoDualPreprocessTest {
    @Test
    void agreesWithPillowTrainingAdapterForUpscalingAndDownscaling() throws Exception {
        int[][] dimensions = {{7,5},{13,31},{32,32},{57,43},{40,65},{111,17}};
        String[] expected = {
                "8EFC1EE91468E1421B73B225711FB42E684F58170D02D2D445EDC53D39191F22",
                "2E8413A222509EF1C3A9696BBC8F9C14CF17529AA1CE464A86137AA997F530A4",
                "CD82CF2D53A47EB11A20B8C3A1FFCE0E9C4BB024684833ADE3E46E02B3FEF771",
                "B53F392EB5F4B356CE75A2FDDF768F9457C41C4772295F420D9F507810217A99",
                "B63E7E59E7BF649CBCA85654000F4800E4C5A498F0314A088BB006F8E6CBF54E",
                "0DBF4111A25548D1DE0D12BBAABE5B5A8226EB6E37AD176414A2E3F88D503351"};
        for (int n = 0; n < dimensions.length; n++) {
            int width = dimensions[n][0], height = dimensions[n][1];
            int[][] raw = new int[height][width];
            for (int y = 0; y < height; y++) for (int x = 0; x < width; x++)
                raw[y][x] = (x * 7 + y * 11 + x * y) % 13 < 3 ? 1 : 0;
            raw[0][0] = raw[height - 1][width - 1] = 1;
            float[] actual = TopoDualPreprocess.image32(raw);
            byte[] bytes = new byte[actual.length];
            for (int i = 0; i < bytes.length; i++) bytes[i] = (byte) actual[i];
            String hash = HexFormat.of().withUpperCase().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
            assertEquals(expected[n], hash, width + "x" + height);
        }
    }
}
