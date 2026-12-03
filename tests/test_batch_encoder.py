"""Cross-language wire compatibility using the actual firmware encoder."""
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone

from batch_protocol import HEADER, RECORD, decode_batch


@unittest.skipUnless(shutil.which('c++'), 'C++ compiler unavailable')
class FirmwareEncoderTest(unittest.TestCase):
    def test_real_cpp_encoder_matches_python_receiver(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            tmp = pathlib.Path(folder)
            (tmp/'freertos').mkdir()
            (tmp/'Arduino.h').write_text('#pragma once\n#include <stdint.h>\n')
            (tmp/'freertos/FreeRTOS.h').write_text('#pragma once\n')
            (tmp/'freertos/queue.h').write_text('#pragma once\nusing QueueHandle_t=void*;\n')
            (tmp/'test.cpp').write_text('''
#include <cstdio>
#include "batch_protocol.h"
int main() {
  Position p={}; p.gpsFix=true; p.latitude=-1.265; p.longitude=36.811;
  p.speed=12.3; p.hdop=2.3; p.satellites=7; p.mpuValid=true; p.rmsMovement=.005;
  p.epoch=1767225600;
  CompactSample s=compactSample(p); uint8_t out[20]; encodeRecord(out,s,p.epoch);
  return fwrite(out,1,20,stdout)==20 ? 0 : 1;
}
''')
            subprocess.run(['c++', '-std=c++11', '-I'+str(tmp),
                            '-I'+str(root/'firmware/src/uploader'), str(tmp/'test.cpp'),
                            '-o', str(tmp/'encoder')], check=True, capture_output=True)
            encoded = subprocess.check_output([str(tmp/'encoder')])
        self.assertEqual(len(encoded), 20)
        self.assertEqual(RECORD.unpack(encoded), (1767225600, -1265000, 36811000, 123, 23, 7, 5, 3, 0))
        decoded = decode_batch(HEADER.pack(b'TRK1', 1)+encoded, 'test', datetime.now(timezone.utc))
        self.assertEqual(decoded[0]['gps']['speed_kmh'], 12.3)
