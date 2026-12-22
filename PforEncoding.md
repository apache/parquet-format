<!--
  - Licensed to the Apache Software Foundation (ASF) under one
  - or more contributor license agreements.  See the NOTICE file
  - distributed with this work for additional information
  - regarding copyright ownership.  The ASF licenses this file
  - to you under the Apache License, Version 2.0 (the
  - "License"); you may not use this file except in compliance
  - with the License.  You may obtain a copy of the License at
  -
  -   http://www.apache.org/licenses/LICENSE-2.0
  -
  - Unless required by applicable law or agreed to in writing,
  - software distributed under the License is distributed on an
  - "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
  - KIND, either express or implied.  See the License for the
  - specific language governing permissions and limitations
  - under the License.
  -->

PFOR (Patched Frame of Reference) Encoding
====

This file contains the detailed specification of the
[PFOR encoding](Encodings.md#PFOR) (`PFOR = 11`).

The values that reach the packed stream are called *residuals* throughout this
file, in both modes: a residual is what remains after the frame of reference
is subtracted, whether the frame was subtracted from a value or from a
difference.

The key words "MUST", "MUST NOT", "SHOULD" and "MAY" in this file are to be
interpreted as described in [RFC 2119](https://www.rfc-editor.org/rfc/rfc2119) and
[RFC 8174](https://www.rfc-editor.org/rfc/rfc8174) when, and only when, they appear in
all capitals.

## Overview

PFOR encoding consists of a 7-byte PFOR header followed by an offset array and zero
or more encoded vectors (batches of values). Each vector contains up to
`vector_size` elements (default 1024). A page with `num_elements` 0 has no vectors and
an empty offset array, and is 7 bytes long.

PFOR encodes the values of a data page (DataPageHeader or DataPageHeaderV2). A writer
MUST NOT use it for a dictionary page.

```
+-------------+-----------------------------+--------------------------------------+
|   Header    |        Offset Array         |            Vector Data               |
|  (7 bytes)  |   (num_vectors * 4 bytes)   |            (variable)                |
+-------------+------+------+-----+---------+----------+----------+-----+----------+
| PFOR Header | off0 | off1 | ... | off N-1 | Vector 0 | Vector 1 | ... | Vec N-1  |
|  (7 bytes)  | (4B) | (4B) |     |  (4B)   |(variable)|(variable)|     |(variable)|
+-------------+------+------+-----+---------+----------+----------+-----+----------+
```

The compression pipeline for each vector is:

```
                    Input: integer array
                              |
                              v
    +----------------------------------------------------------+
    |  0. DELTA MODE (optional, writer's choice)               |
    |     start_value = values[0]                              |
    |     d[0] = 0                                             |
    |     d[i] = (unsigned)values[i] - (unsigned)values[i-1]   |
    |     Steps 1..4 then run on d[] instead of values[]       |
    +----------------------------------------------------------+
                              |
                              v
    +----------------------------------------------------------+
    |  1. FRAME OF REFERENCE (FOR)                             |
    |     frame = a value of the writer's choosing, often min  |
    |     residual[i] = (unsigned)values[i] - (unsigned)frame  |
    +----------------------------------------------------------+
                              |
                              v
    +----------------------------------------------------------+
    |  2. COST-MODEL BIT WIDTH SELECTION                       |
    |     For each candidate bit_width b:                      |
    |       total_cost = packing_cost + exception_cost         |
    |     Select b that minimizes total_cost                   |
    +----------------------------------------------------------+
                              |
                              v
    +----------------------------------------------------------+
    |  3. EXCEPTION EXTRACTION                                 |
    |     Residuals exceeding mask are exceptions              |
    |     Replace with 0 placeholder in residual array         |
    +----------------------------------------------------------+
                              |
                              v
    +----------------------------------------------------------+
    |  4. BIT PACKING                                          |
    |     Pack each residual into bit_width bits               |
    +----------------------------------------------------------+
                              |
                              v
                   Output: Serialized vector bytes
```

## Page Layout

### Header (7 bytes)

All multi-byte values are little-endian.

```
 Byte:    0              1               2              3    4    5    6
       +----------------+---------------+--------------+----+----+----+----+
       | packing        | log_vector    | value_byte   |     num_elements  |
       | _mode          | _size         | _width       |     (int32 LE)    |
       +----------------+---------------+--------------+----+----+----+----+
```

| Offset | Field | Size | Type | Description |
|--------|-------|------|------|-------------|
| 0 | packing_mode | 1 byte | uint8 | Packing mode: 0 = FOR + bit-packing; 1 = FastLanes layout for full delta vectors (see [FastLanes Layout](#fastlanes-layout)). Every other value is invalid. |
| 1 | log_vector_size | 1 byte | uint8 | log2(vector\_size). MUST be in \[3, 15\]. Default: 10 (vector size 1024) |
| 2 | value_byte_width | 1 byte | uint8 | Bytes per integer value: 4 (INT32) or 8 (INT64) |
| 3 | num_elements | 4 bytes | int32 | Number of non-null values in the page. MUST NOT be negative. |

The number of vectors is `ceil(num_elements / vector_size)`. The last vector can
contain fewer than `vector_size` elements.

**Note:** The `value_byte_width` field makes pages self-describing. While the
column type is available from the Parquet schema, including it in the header
enables independent validation and debugging without schema context.

**Note:** The number of elements per vector and the packed data size are NOT stored
in the header. They are derived:
* Elements per vector: `vector_size` for all vectors except the last, which can be
  smaller.
* Packed data size: `ceil(num_elements_in_vector * bit_width / 8)`.

### Offset Array

Immediately following the header is an array of `num_vectors` little-endian uint32
values. Each offset gives the byte position of the corresponding vector's data,
measured from the start of the offset array itself.

The first offset equals `num_vectors * 4` (pointing just past the offset array).
Each subsequent offset equals the previous offset plus the stored size of the
previous vector. No padding is inserted between vectors, and nothing follows the last
one: a writer MUST NOT write bytes after the last vector, and a reader MAY reject a
page that has them.

A page with no vectors has an empty offset array, and nothing follows its PFOR header.
A writer MUST NOT write bytes after the header of such a page, and a reader MAY reject a
page that has them.

Offsets are relative to the start of the offset array. A vector's absolute byte position
is `pfor_data_start + 7 + offset`, where `pfor_data_start` is the first byte of the PFOR
header within the *decoded* page data (after decompression and after any repetition and
definition levels) and `7` is the size of the PFOR header. (When the page is
uncompressed and carries no repetition or definition levels, `pfor_data_start` coincides
with the first byte after the page's Thrift header.)

Offsets are uint32, so the bytes that follow the PFOR header MUST NOT exceed
2^32 - 1. A writer that would exceed it MUST split the values across more pages.

### Vector Format

Each vector is self-describing and contains the FOR metadata, bit-packed residual
values, and exception data. A vector in the delta mode carries one more field, its
start value, after the metadata. A FastLanes delta vector also carries lane bases
after the start value (see [FastLanes Layout](#fastlanes-layout)). The packed residuals
follow.

```
+------------------+---------------+---------------+----------------+--------------------+-----------------+
|  PforVectorInfo  |  StartValue   |   LaneBases   |  PackedValues  | ExceptionPositions | ExceptionValues |
|  (7B or 11B)     | (0B, 4B, 8B)  | (0B, 5B-129B) |   (variable)   |     (variable)     |   (variable)    |
+------------------+---------------+---------------+----------------+--------------------+-----------------+
```

Vector header sizes:

| Type   | PforVectorInfo | Total Header, plain | Total Header, delta mode | Total Header, FastLanes delta |
|--------|----------------|---------------------|--------------------------|-------------------------------|
| INT32  | 7 bytes        | 7 bytes             | 11 bytes                 | 16 to 140 bytes               |
| INT64  | 11 bytes       | 11 bytes            | 19 bytes                 | --                            |

A FastLanes delta vector is a vector that uses the layout of packing mode 1 (see
[Which Vectors Use It](#which-vectors-use-it)). Its header adds the packed lane bases
after StartValue, 5 to 129 bytes (see [Lane Bases](#lane-bases)).

Data section sizes:

| Section             | Size Formula                              | Description                  |
|---------------------|-------------------------------------------|------------------------------|
| StartValue          | value\_byte\_width bytes, or 0            | Present only in the delta mode |
| LaneBases           | 5 + ceil(31 * base\_width / 8) bytes, or 0 | Present only in a FastLanes delta vector; see [Lane Bases](#lane-bases) |
| PackedValues        | ceil(N * bit\_width / 8)                  | Bit-packed residual values   |
| ExceptionPositions  | num\_exceptions * 2 bytes                 | uint16 indices of exceptions |
| ExceptionValues     | num\_exceptions * value\_byte\_width bytes | Original values, or differences in the delta mode |

#### PforVectorInfo for INT32 (7 bytes)

```
 Byte:    0    1    2    3       4          5       6
       +----+----+----+----+-----------+---------+---------+
       | frame_of_reference | bit_width |  num_exceptions   |
       |    (int32 LE)      |  (uint8)  |   (uint16 LE)     |
       +----+----+----+----+-----------+---------+---------+
```

| Offset | Field | Size | Type | Description |
|--------|-------|------|------|-------------|
| 0 | frame_of_reference | 4 bytes | int32 | Subtracted from every value in the vector, or from every difference in the delta mode. Any value of the type; see [Frame of Reference](#frame-of-reference). |
| 4 | bit_width | 1 byte | uint8 | Bits per packed residual value in bits 0..6; bit 7 is the delta flag. Range: \[0, 32\]. |
| 5 | num_exceptions | 2 bytes | uint16 | Number of exception values in this vector. At most the number of elements in the vector. |

#### PforVectorInfo for INT64 (11 bytes)

```
 Byte:    0    1    2    3    4    5    6    7       8          9      10
       +----+----+----+----+----+----+----+----+-----------+---------+---------+
       |          frame_of_reference           | bit_width |  num_exceptions   |
       |              (int64 LE)               |  (uint8)  |   (uint16 LE)     |
       +----+----+----+----+----+----+----+----+-----------+---------+---------+
```

| Offset | Field | Size | Type | Description |
|--------|-------|------|------|-------------|
| 0 | frame_of_reference | 8 bytes | int64 | Subtracted from every value in the vector, or from every difference in the delta mode. Any value of the type; see [Frame of Reference](#frame-of-reference). |
| 8 | bit_width | 1 byte | uint8 | Bits per packed residual value in bits 0..6; bit 7 is the delta flag. Range: \[0, 64\]. |
| 9 | num_exceptions | 2 bytes | uint16 | Number of exception values in this vector. At most the number of elements in the vector. |

Bits 0..6 of `bit_width` hold the width; bit 7 is the delta flag. A reader MUST mask
off bit 7 before comparing the width against the type's maximum, and MUST read the
flag: it decides whether a StartValue field is present, so a reader that skips it reads
the packed residuals from the wrong offset.

The width takes seven bits because its range is 0..64 inclusive. A reader that masks
with six bits reads an INT64 vector of width 64 as width 0, which decodes without an
error to a constant vector.

The `num_exceptions` field is unsigned so that its bound, the vector size, is
representable: the maximum vector size is 32768, one past the largest signed 16-bit
value.

#### StartValue

Present only when the delta flag is set, in which case it is one value in the
column's integer type (4 bytes little-endian for INT32, 8 for INT64), holding the
vector's first value. It follows PforVectorInfo. PackedValues follows it, except in a
FastLanes delta vector, where the lane bases come between them.

Because each delta vector stores its own start value, a reader can decode any vector
without the ones before it. A plain vector has no StartValue field.

#### PackedValues

The FOR-encoded residuals, bit-packed into
`ceil(num_elements_in_vector * bit_width / 8)` bytes. In the delta mode these are the
residuals of the differences between successive values, not of the values. Values are
packed from the least significant bit of each byte to the most significant bit, in the
bit order of the [RLE/Bit-Packing Hybrid](Encodings.md#RLE) encoding. A FastLanes delta
vector packs them in the lane container instead (see
[FastLanes Layout](#fastlanes-layout)).

The packed values are not padded to a multiple of 8 values. When the element count
times `bit_width` is not a multiple of 8, the last byte has unused high bits. A writer
MUST set them to 0, and a reader MUST ignore them.

A writer MUST pack 0 at each exception position as a placeholder. The actual exception
values are stored separately and patched during decoding, and a reader MUST ignore the
packed value at an exception position.

If `bit_width` is 0, no bytes are stored: every residual is zero. In a plain vector
that means every value not named as an exception equals `frame_of_reference`. In a
delta vector it means every difference not named as an exception equals
`frame_of_reference`, so the values step by the frame from `start_value`, with the
patched positions breaking the step. A writer that follows [Delta Mode](#delta-mode)
stores `d[0]` as 0, so it produces such a vector with no exceptions only with a frame
of 0, where every value equals `start_value`. [Decoding](#decoding) defines the result
for any frame.

#### ExceptionPositions

An array of `num_exceptions` little-endian uint16 values, each giving
the 0-based index within the vector of an exception value. In a FastLanes delta vector
each is the slot position `p` instead (see [FastLanes Layout](#fastlanes-layout)).

Writers MUST write strictly increasing positions within a vector. A reader MAY reject
a vector whose positions are not strictly increasing. A reader that accepts such a
vector applies the patches in stored order, so a repeated position takes the last of
its values.

#### ExceptionValues

An array of `num_exceptions` values in the column's integer type (4 bytes
little-endian for INT32, 8 bytes for INT64), stored in the same order as the
corresponding positions. These are never residuals: each is the value the packed
stream would have carried had it fitted. In a plain vector that is the original
integer value; in a delta vector it is the difference, which the reader patches in
before the prefix sum so that a patched difference is summed like any other.

## Encoding

For each vector a writer chooses whether to difference, a frame of reference and a bit
width. None of these choices is fixed by this specification: any frame, width and set of
exceptions that the layout can express is valid, and the cost model below is how a
writer finds a small one. A writer that always declines to difference produces valid
pages.

### Delta Mode

Before it chooses a frame and a bit width, a writer MAY replace the vector's values with
the differences between successive values:

```
start_value = values[0]
d[0]        = 0
d[i]        = (signed)((unsigned)values[i] - (unsigned)values[i-1])   for i > 0
```

The frame, the width, the exceptions and the packing then operate on `d[]` in place of
`values[]`. The writer sets bit 7 of `bit_width` and writes `start_value` in the
StartValue field.

The subtraction is modular, but what it produces is an ordinary signed value in the
column's type, and it is not zigzag-encoded. A vector with negative differences
is handled by the frame instead: a frame at or below the smallest difference makes
every residual fit without a sign, which is the same mechanism a plain vector uses
for negative values. `d[0]` is defined as 0 rather than as `values[0]` so that
the first element does not force a wide frame or an exception of its own; the reader
adds `start_value` to it.

Both the differencing and the prefix sum that reverses it MUST be computed on the
unsigned bit patterns. Signed overflow is undefined behavior in some languages, and a
column spanning the type's range overflows; computed modulo the type width in both
directions, the values round-trip exactly.

Whether to difference is the writer's choice. Differencing makes the residuals smaller
on data whose successive values are close (such as sorted keys, timestamps and counters)
and larger on data where they are not, and a delta vector also stores a full-width start
value. One way to decide is to run the cost model of the next section twice, once on the
values and once on the differences, and keep the smaller result. A writer that leaves
the mode off for a column still writes pages every reader accepts.

### Frame of Reference

The frame of reference is subtracted from every value in the vector, or from every
difference when the delta mode is in use:

```
residual[i] = (unsigned)values[i] - (unsigned)frame_of_reference
```

Both operands are cast to the unsigned type before the subtraction, so it is modular
and cannot overflow a signed type when the values span a large range (e.g., INT32\_MIN
to INT32\_MAX).

Which frame to use is the writer's choice. Any value of the column's type is
valid: the frame is stored at full width in the vector info, and a reader only adds it
back. With the frame at the minimum, every residual fits without a sign; a writer MAY
use the minimum.

A writer MAY also choose a frame above the minimum. With the frame at the minimum,
no value lies below the frame, so one value far below a tight cluster sets the bit width
to the whole distance from the cluster. With the frame on the cluster, the width covers
the cluster's spread and the low values become exceptions. A value below the frame wraps
under the modular subtraction to a residual too large for `bit_width`, the same test a
value above the packed window fails, so it is stored as an ordinary exception holding
the original value. Exceptions carry no sign or direction.

A reader needs no extra step: steps 2 and 3 of [Decoding](#decoding) add the frame and
then overwrite the exception positions, which gives the same values wherever the frame
sits. Two writers MAY choose different frames for the same input, and both pages decode
to the same values.

A writer costs a frame candidate with the same expression the [cost
model](#cost-model-bit-width-selection-informative) applies to the residuals it
produces, so the frame and the width are chosen together. This specification does not
prescribe how a writer enumerates candidates.

### Cost-Model Bit Width Selection (informative)

The cost model evaluates every candidate bit width and selects the one that
minimizes total encoded size. It runs on the residuals as given, so it assumes the
delta decision is already made. Plain FOR encoding instead uses the bit width of the
maximum residual. This cost model is informative, not normative: a writer MAY pack at
any width from 0 to the type's maximum, since a reader decodes every width the same
way, and the model below is one way to find a small encoding.

**Algorithm:**

1. Build a histogram `H[b]` where `H[b]` = number of residuals requiring exactly
   `b` bits (using `bits_required(residual) = ceil(log2(residual + 1))`, with
   `bits_required(0) = 0`).

2. For each candidate bit width `b` from 0 to `max_bits` (32 for INT32, 64
   for INT64):

   ```
   num_exceptions_b = sum(H[k] for k = b+1 to max_bits)
   packing_cost     = num_elements * b
   exception_cost   = num_exceptions_b * (16 + value_byte_width * 8)
   total_cost_b     = packing_cost + exception_cost
   ```

   Where:
   * `16` = bits for exception position (uint16)
   * `value_byte_width * 8` = bits for exception value (32 or 64)

3. Select the bit width `b` that minimizes `total_cost_b`.

**Implementation note:** The histogram can be accumulated incrementally. Starting
from `b = max_bits` and working downward, `num_exceptions` accumulates as each
bit width bucket is passed. This makes the search O(max\_bits).

### Exception Extraction

After selecting the bit width:

1. Compute `mask = (1 << bit_width) - 1` (for bit\_width < max\_bits; if
   bit\_width equals max\_bits, there are no exceptions).
2. For each residual where `residual[i] > mask`:
   * Record the position `i` in the exception positions array.
   * Record the unreduced value in the exception values array: `values[i]` in a
     plain vector, `d[i]` in a delta vector.
   * Replace `residual[i]` with 0 in the residual array (placeholder for bit-packing).

### Bit-Packing

Pack the residuals (with exception placeholders set to 0) using `bit_width` bits
per value. The packing order is LSB-first, as in the
[RLE/Bit-Packing Hybrid](Encodings.md#RLE) encoding, without padding to a multiple of 8
values (see [PackedValues](#packedvalues)).

## Decoding

```
                    Input: Serialized vector bytes
                              |
                              v
    +----------------------------------------------------------+
    |  1. BIT UNPACKING                                        |
    |     Unpack num_elements values at bit_width bits each    |
    +----------------------------------------------------------+
                              |
                              v
    +----------------------------------------------------------+
    |  2. REVERSE FOR                                          |
    |     values[i] = residual[i] + frame_of_reference         |
    +----------------------------------------------------------+
                              |
                              v
    +----------------------------------------------------------+
    |  3. PATCH EXCEPTIONS                                     |
    |     values[pos[j]] = exception_values[j]                 |
    +----------------------------------------------------------+
                              |
                              v
    +----------------------------------------------------------+
    |  4. PREFIX SUM (delta mode only)                         |
    |     acc = start_value                                    |
    |     for i: acc += values[i]; values[i] = acc             |
    +----------------------------------------------------------+
                              |
                              v
                  Output: Original integer array
```

A FastLanes delta vector in a page in packing mode 1 is decoded as
[Decoding a FastLanes Vector](#decoding-a-fastlanes-vector) describes. Every other
vector is decoded as follows.

For each vector, read PforVectorInfo from the vector header. Mask bit 7 off `bit_width`
to get the width, and keep bit 7 as the delta flag. If the delta flag is set, read
StartValue from the `value_byte_width` bytes that follow the header; the packed
residuals begin after it. A reader MUST check that the StartValue bytes are within the
page before reading them. A bound check made before the flag was read does not cover
them. Then run the steps the diagram shows:

1. Unpack `bit_width`-bit unsigned integers from PackedValues.
2. Add `frame_of_reference` to each unpacked integer, in the unsigned type.
3. Patch exceptions: for each (position, value) in the exception arrays,
   overwrite the decoded output at that position with the stored value, in stored
   order.
4. If the delta flag is set, replace the output with its running sum, starting from
   `start_value`:

   ```
   acc = (unsigned)start_value
   for i in 0 .. num_elements-1:
     acc += (unsigned)output[i]
     output[i] = (signed)acc
   ```

The sum MUST come after the patch, not before. An exception in a delta vector is a
difference like any other, and summing first would carry its zero placeholder into
every value that follows it. The sum MUST also run on the unsigned bit patterns,
matching how the writer took the differences.

**Special case:** If `bit_width == 0` and `num_exceptions == 0`, every residual is
zero, so a reader can fill the output instead of unpacking. In a plain vector every
value is `frame_of_reference`. In a sequential delta vector every difference is
`frame_of_reference`, so the values are `start_value + (i + 1) * frame_of_reference`;
a writer that follows [Delta Mode](#delta-mode) stores `d[0]` as 0 and therefore
writes such a vector only with a frame of 0, where every value is `start_value`. In a
FastLanes delta vector each lane steps from its own base, so the value at index
`start(l) + k` is `base(l) + (k + 1) * frame_of_reference`. The decoding steps define
the result in every case, and a fill MUST produce the same values they do.

### Reader Validation

A PFOR page is read from bytes that can be truncated or corrupt, and the fields below
size the reads and writes that follow them. A reader MUST reject a page in which any of
the following holds, rather than derive a length from the field and continue:

| Check | Field |
|-------|-------|
| Fewer than 7 bytes remain for the PFOR header | -- |
| `packing_mode` is not 0 or 1 | packing_mode |
| `packing_mode` is 1 and `value_byte_width` is not 4 or `log_vector_size` is not 10 | packing_mode |
| `value_byte_width` disagrees with the column's physical type | value_byte_width |
| `log_vector_size` is outside \[3, 15\] | log_vector_size |
| `num_elements` is negative, or exceeds the `num_values` of the data page header | num_elements |
| The offset array for `ceil(num_elements / vector_size)` vectors does not fit in the page | -- |
| The page has vectors and its first offset is not `num_vectors * 4`, an offset is not larger than the one before it, or `7 + offset` is at or past the end of the page (offsets count from the end of the PFOR header) | offset array |
| Fewer bytes remain than PforVectorInfo needs, plus StartValue when the delta flag is set, plus the 5-byte `(base_frame, base_width)` header of a FastLanes vector | bit_width |
| `base_width` of a FastLanes vector's lane bases exceeds 32 | base_width |
| Fewer than `ceil(31 * base_width / 8)` bytes remain for a FastLanes vector's packed lane-base gaps | base_width |
| `bit_width`, after masking off bit 7, exceeds 32 for INT32 or 64 for INT64 | bit_width |
| `num_exceptions` exceeds the number of elements in the vector | num_exceptions |
| The packed values and the exception sections do not fit in the bytes that remain | bit_width, num_exceptions |
| Any exception position is at or past the vector's element count | exception positions |

`bit_width`, `base_width` and `num_exceptions` need explicit range checks because none
of them produces a short read when it is wrong: each still names a length the reader
can act on. An
exception position needs one because it indexes output the reader has already sized,
so a position past the end is a write outside that buffer.

`num_values` counts the page's nulls, so the bound on `num_elements` does not tie it to
the number of non-null values. A reader MUST fail, rather than return fewer values, when
it is asked to decode more values than `num_elements`; a page whose definition levels
mark more non-null values than `num_elements` is rejected this way. A reader that knows
the page's non-null count MAY reject a page whose `num_elements` differs from it.

A gap or an overlap between vectors passes the offset checks and leaves every read
inside the page. A writer MUST place each vector immediately after the one before it,
as [Offset Array](#offset-array) describes, and a reader MAY reject an offset that
differs from the previous offset plus the previous vector's size.

## FastLanes Layout

Packing mode 1 stores the full delta vectors of an INT32 page in the layout of the
FastLanes paper (Afroozeh and Boncz, "The FastLanes Compression Layout: Decoding >100
Billion Integers per Second with Scalar Code", VLDB 2023). The layout splits a vector's
single chain of 1024 dependent additions into 32 independent chains, which a reader can
advance together with one vector addition per step.

### Which Vectors Use It

A page in packing mode 1 has `value_byte_width` 4 and `log_vector_size` 10. In such a
page, a vector uses the FastLanes layout when its delta flag is set and it holds 1024
elements. Every other vector in the page, which is every plain vector and a shorter last
vector, uses the layout of packing mode 0 unchanged. A reader decides which layout a
vector uses from the page's packing mode, the vector's delta flag and its element count;
nothing else in the vector records it.

A writer MAY declare packing mode 1 for a page in which no vector uses the FastLanes
layout, such as a page of plain vectors or a page of fewer than 1024 values. A reader
MUST accept such a page and decode it as it would in packing mode 0.

### Positions

The 1024 slots of a FastLanes vector are numbered by position `p` in 0..1023, arranged
as 32 rows of 32 lanes: row `p div 32`, lane `p mod 32`. With
`FL_ORDER = [0, 4, 2, 6, 1, 5, 3, 7]`:

```
index(p)    = (p mod 16) * 64 + FL_ORDER[(p div 16) mod 8] * 8 + (p div 128)
start(l)    = (l mod 16) * 64 + FL_ORDER[l div 16] * 8
pos(l, k)   = FL_ORDER[k div 8] * 16 + (k mod 8) * 128 + l
```

`index(p)` is the index within the vector of the value whose difference is stored at
position `p`. Lane `l` holds the 32 consecutive values at indices `start(l)` to
`start(l) + 31`, and the `k`-th of them, at index `start(l) + k`, is stored at position
`pos(l, k)`, so `index(pos(l, k)) = start(l) + k`.

`index` is the permutation the paper calls the Unified Transposed Layout. It does not
depend on the lane width, and the FastLanes reference implementation applies the same
permutation to 8, 16, 32 and 64-bit values
([transpose](https://github.com/cwida/FastLanes/blob/f0edc1020a538f1f8098640fce8347c9ac247a0d/publications/data_parallelized_encodings/fls_generated/fallback/scalar_av_uf1/fallback_scalar_av_1024_uf1_transpose_src.cpp)).
As a check, `index(p)` for `p` from 0 to 31 is:

```
  0   64  128  192  256  320  384  448  512  576  640  704  768  832  896  960
 32   96  160  224  288  352  416  480  544  608  672  736  800  864  928  992
```

### FastLanes Vector Format

```
+------------------+------------+------------------+----------------+--------------------+-----------------+
|  PforVectorInfo  | StartValue |    LaneBases     |  PackedValues  | ExceptionPositions | ExceptionValues |
|      (7B)        |    (4B)    |  (5B + packed)   |  (128 * bw B)  |     (variable)     |   (variable)    |
+------------------+------------+------------------+----------------+--------------------+-----------------+
```

* **LaneBases**: the 31 lane bases for lanes 1 to 31, stored as a frame, a width and 31
  packed lane-base gaps (see [Lane Bases](#lane-bases)). A writer MUST store bases such
  that for `l` in 1..31 the base of lane `l` is `values[start(l) - 1]`, the value at
  index `start(l) - 1` of the vector. The base of lane 0 is StartValue.
* **PackedValues**: the residuals of the differences `d[]` defined in
  [Delta Mode](#delta-mode), placed so that position `p` holds the residual of
  `d[index(p)]`, and packed in the FastLanes container described below.
* **ExceptionPositions**: positions `p`, not indices within the vector, strictly
  increasing as in a sequential vector.
* **ExceptionValues**: the difference `d[index(p)]` for each listed position.

PforVectorInfo, StartValue, the frame of reference, the bit width and the exceptions
otherwise mean what they mean in a sequential delta vector. The residuals are those of
the sequential delta vector, placed in a different order.

The stored lane bases define the decoded values: each lane's running sum starts from
its stored base, as [Decoding a FastLanes Vector](#decoding-a-fastlanes-vector) shows,
and not from a sum of the differences before it. A reader MAY reject a vector in which
a stored base differs from the decoded value at index `start(l) - 1`.

### Lane Bases

Every `start(l)` is a multiple of 32, so the 32 lanes' runs begin at indices 0, 32,
64, ..., 992. Let `B[m]` be the base of the run that begins at index `32 * m`, taking
the vector's values modulo 2^32:

```
B[0] = StartValue
B[m] = values[32 * m - 1]            for m = 1 .. 31
base(l) = B[start(l) div 32]         = B[2 * (l mod 16) + (l div 16)]
```

The vector stores the 31 consecutive run-base differences `B[m] - B[m-1]` as a frame of
reference and a width, as a vector stores its own differences:

```
 Byte:    0    1    2    3      4         5 ...
       +----+----+----+----+------------+------------------------------+
       |    base_frame     | base_width |  gaps, ceil(31 * base_width  |
       |    (int32 LE)     |  (uint8)   |  / 8) bytes                  |
       +----+----+----+----+------------+------------------------------+
```

* **base\_frame**: an int32.
* **base\_width**: 0 to 32.
* **gaps**: for `m` from 1 to 31, the frame-subtracted residual
  `g[m] = (B[m] - B[m-1]) - base_frame` modulo 2^32 of the consecutive run-base
  difference `B[m] - B[m-1]`. The 31 packed gaps are stored at `base_width` bits each in
  the order of `m` as one little-endian bit stream, as in the sequential layout of
  packing mode 0. When `31 * base_width` is not a multiple of 8, the last byte has
  unused high bits: a writer MUST set padding bits to 0, and a reader MUST ignore them.
  With `base_width` 0, no bytes are stored.

A reader computes `B[0] = StartValue` and `B[m] = B[m-1] + g[m] + base_frame` modulo
2^32, and gives lane `l` the base `B[start(l) div 32]`.

A writer SHOULD set `base_frame` to the smallest of the 31 run-base differences
`B[m] - B[m-1]`, read as an int32, and `base_width` to the bits required for the
largest packed gap `g[m]`. That minimizes the field when the run-base differences do
not wrap across signed 32-bit bounds, and a reader MUST accept any frame and width that
reproduce the bases. The field is `5 + ceil(31 * base_width / 8)` bytes, from 5 to 129.
It is smaller than the 124 bytes of 31 unpacked int32 values when `base_width` is 30 or
less.

Consecutive run bases are 32 differences apart, so each run-base difference
`B[m] - B[m-1]` is about 32 times a typical difference, and a column of small
differences gets a small field.

### The Container

The container packs the 1024 residuals in position order at `bit_width` bits each. It
is `32 * bit_width` little-endian uint32 words, so it has the same size as the
sequential layout's packed values. Lane `l` owns words `j * 32 + l` for `j` from 0 to
`bit_width - 1`, read as one little-endian bit stream: the residual at row `r` of lane
`l` occupies bits `r * bit_width` to `r * bit_width + bit_width - 1` of that stream, and
a residual that runs past the end of a word continues in the low bits of the lane's
next word. Rows are packed in order 0 to 31. With `bit_width` 0, no words are stored.

### Decoding a FastLanes Vector

1. Rebuild the 32 lane bases from the packed lane bases (see [Lane Bases](#lane-bases)).
2. Unpack the container into `grid[0..1023]` in position order, add
   `frame_of_reference` to each value modulo 2^32, and overwrite each listed
   exception position with its stored difference.
3. For each lane `l`, run the lane's chain from its base, modulo 2^32:

   ```
   acc = base(l)                       (base(0) = StartValue)
   for k in 0 .. 31:
     acc += grid[pos(l, k)]
     output[start(l) + k] = acc
   ```

The patch MUST come before the sums, as in a sequential delta vector. The output is in
the vector's original order. A reader MAY run the 32 chains in any order or together,
since none depends on another.

## Example 1: Integer Keys with an Outlier

**Input:** `int32 values[8] = { 100, 102, 101, 103, 100, 99, 50000, 104 }`

**Step 1: Frame of Reference**

min\_val = 99, residuals = \[1, 3, 2, 4, 1, 0, 49901, 5\]

**Step 2: Cost Model**

| Bit Width | Packing Cost | Exceptions | Exception Cost | Total Cost |
|-----------|-------------|------------|----------------|------------|
| 3         | 24 bits     | 1          | 48 bits        | 72 bits    |
| 16        | 128 bits    | 0          | 0 bits         | 128 bits   |

The cost model selects bit\_width = 3 (72 bits < 128 bits).

**Step 3: Exception Extraction**

mask = 7 (for bit\_width = 3). Value 50000 at index 6 has residual 49901 > 7.
* Exception position: \[6\]
* Exception value: \[50000\] (original value)
* Residual array with placeholder: \[1, 3, 2, 4, 1, 0, **0**, 5\]

**Step 4: Bit Packing**

8 values at 3 bits each = 3 bytes.

**Serialized Vector:**

| Section             | Content                                 | Size     |
|---------------------|-----------------------------------------|----------|
| PforVectorInfo      | for=99, bit\_width=3, num\_exceptions=1 | 7 bytes  |
| PackedValues        | \[1, 3, 2, 4, 1, 0, 0, 5\] at 3 bits   | 3 bytes  |
| ExceptionPositions  | \[6\]                                   | 2 bytes  |
| ExceptionValues     | \[50000\]                               | 4 bytes  |
| **Total**           |                                         | **16 bytes** |

Compared to PLAIN encoding (8 * 4 = 32 bytes). Plain FOR would use
bit\_width = 16 (to fit 49901), costing 7 + 16 = 23 bytes. PFOR saves 7 bytes
by accepting one exception.

## Example 2: Uniform Data (No Exceptions)

**Input:** `int32 values[1024]` where all values are between 1000 and 1255.

min\_val = 1000, max\_residual = 255, bit\_width = 8 (same as plain FOR).
No exceptions. PFOR produces identical output to plain FOR encoding.

**Serialized Page:**

| Section          | Size          |
|------------------|---------------|
| Header           | 7 bytes       |
| Offset Array     | 4 bytes       |
| PforVectorInfo   | 7 bytes       |
| PackedValues     | 1,024 bytes   |
| **Total**        | **1,042 bytes** |

Compared to PLAIN encoding (1024 * 4 = 4,096 bytes), the page is 3.9x smaller.

## Example 3: Date Key Column (TPC-DS pattern)

1024 date key values (INT32) ranging from 2,450,815 to 2,453,005 with a few
outlier keys at 2,415,022 (null sentinel) interspersed.

| Metric        | Value       | Calculation                                 |
|---------------|-------------|---------------------------------------------|
| Minimum       | 2,415,022   | The null sentinel                            |
| Plain FOR bw  | 16          | Frame at the minimum: ceil(log2(37,984)) = 16 bits |
| PFOR frame    | 2,450,815   | The cluster's low end, above the sentinel    |
| Max residual  | 2,190       | 2,453,005 - 2,450,815                       |
| PFOR bw       | 12          | ceil(log2(2191)) = 12                       |
| Exceptions    | 10          | The null sentinels, which sit below the frame |

**Size Comparison:**

| Encoding      | Packed  | Exceptions | Vector info | Total       | Compression |
|---------------|---------|------------|-------------|-------------|-------------|
| PLAIN         | 4,096 B | --         | --          | 4,096 bytes | 1.0x        |
| Plain FOR     | 2,048 B | 0 B        | 7 B         | 2,055 bytes | 2.0x        |
| PFOR          | 1,536 B | 60 B       | 7 B         | 1,603 bytes | 2.6x        |

PFOR is 22% smaller than plain FOR: the frame on the cluster narrows the bit width from
16 to 12, and the 10 sentinels below the frame become exceptions. With the frame at the
minimum the residuals reach 37,983, which 12 bits cannot hold.

## Example 4: Delta Mode

**Input:** `int64 values[1024]` where `values[i] = 1700000000000 + i * 7`, a timestamp
column sampled at a fixed interval.

Undifferenced, the frame is 1,700,000,000,000 and the residuals run to
1023 * 7 = 7,161, so bits\_required(7,161) = 13 and there are no exceptions:
`11 + ceil(1024 * 13 / 8)` = 1,675 bytes.

Differenced, `start_value` = 1,700,000,000,000 and `d` = \[0, 7, 7, ..., 7\]. A frame
at min(`d`) = 0 leaves residuals of 0 and 7, so bit\_width = 3 with no exceptions:

| Section             | Content                                                | Size     |
|---------------------|--------------------------------------------------------|----------|
| PforVectorInfo      | for=0, bit\_width=3 with bit 7 set, num\_exceptions=0  | 11 bytes |
| StartValue          | 1,700,000,000,000                                      | 8 bytes  |
| PackedValues        | \[0, 7, 7, ..., 7\] at 3 bits                          | 384 bytes |
| **Total**           |                                                        | **403 bytes** |

A frame of 7 gives a smaller vector. Every difference but `d[0]` is then a residual of
0, so bit\_width = 0 and nothing is packed at all; `d[0]` falls below the frame and
becomes the vector's one exception:

| Section             | Content                                                | Size     |
|---------------------|--------------------------------------------------------|----------|
| PforVectorInfo      | for=7, bit\_width=0 with bit 7 set, num\_exceptions=1  | 11 bytes |
| StartValue          | 1,700,000,000,000                                      | 8 bytes  |
| PackedValues        | nothing: bit\_width is 0                               | 0 bytes  |
| ExceptionPositions  | \[0\]                                                  | 2 bytes  |
| ExceptionValues     | \[0\], the difference `d[0]`                           | 8 bytes  |
| **Total**           |                                                        | **29 bytes** |

Both are valid vectors and a reader decodes them the same way: add the frame, patch the
exceptions, prefix-sum from the start value. A writer that searches the frame writes the
second. It is 58x smaller than the undifferenced vector, against 4.2x for the frame at
the minimum; `d[0]` is the value below the frame that becomes the exception (see [Frame
of Reference](#frame-of-reference)).

Now add one gap to the same column: from `values[500]` on, every value is a further
1,000,000,000 larger. Then `d[500]` = 1,000,000,007 and every other difference is
still 7. Packing all of them needs bits\_required(1,000,000,007) = 30 bits, while
bit\_width = 3 with `d[500]` as an exception costs `1024 * 3 + 1 * (16 + 64)` = 3,152
bits, so with the frame at 0 the cost model keeps width 3. A frame of 7 gives a smaller
vector, with two exceptions and nothing packed; the table below uses width 3 because it
shows the patch order, which is the same for both:

| Section             | Content                                                 | Size     |
|---------------------|---------------------------------------------------------|----------|
| PforVectorInfo      | for=0, bit\_width=3 with bit 7 set, num\_exceptions=1   | 11 bytes |
| StartValue          | 1,700,000,000,000                                       | 8 bytes  |
| PackedValues        | \[0, 7, ..., **0**, ..., 7\] at 3 bits                  | 384 bytes |
| ExceptionPositions  | \[500\]                                                | 2 bytes  |
| ExceptionValues     | \[1,000,000,007\], the difference `d[500]`             | 8 bytes  |
| **Total**           |                                                         | **413 bytes** |

The reader unpacks, adds the frame, overwrites index 500 with 1,000,000,007, and
only then runs the prefix sum. Patching after the sum would leave the placeholder 0
in place for the sum, so every value from index 500 onward would come out
1,000,000,007 too small, and index 500 itself would hold a difference where a value
belongs.

## Example 5: FastLanes Delta Vector

**Input:** `int32 values[1024]` where `values[i] = 7 * i`, stored as a full delta vector
in a page in packing mode 1.

The differences are `d` = \[0, 7, 7, ..., 7\]. As in Example 4, a frame of 7 makes
every residual 0 except that of `d[0]`, which falls below the frame, so bit\_width = 0
and the vector has one exception. The exception is stored at position `p` = 0, because
`index(0)` = 0, and holds the difference `d[0]` = 0.

The base of lane `l` is `values[start(l) - 1]` = `7 * (start(l) - 1)`. Lane 1 starts at
index 64, so its base is 441. Lane 16 starts at index 32, so its base is 217. The 31
bases, for lanes 1 to 31 in order, are the following. The vector stores them packed, as
Example 6 shows, and a reader rebuilds them from the packed field:

```
 441   889  1337  1785  2233  2681  3129  3577  4025  4473  4921  5369  5817  6265  6713
 217   665  1113  1561  2009  2457  2905  3353  3801  4249  4697  5145  5593  6041  6489
6937
```

| Section             | Content                                                | Size      |
|---------------------|--------------------------------------------------------|-----------|
| PforVectorInfo      | for=7, bit\_width=0 with bit 7 set, num\_exceptions=1  | 7 bytes   |
| StartValue          | 0                                                      | 4 bytes   |
| LaneBases           | `base_frame` 217, `base_width` 3, 12 gap bytes         | 17 bytes  |
| PackedValues        | nothing: bit\_width is 0                               | 0 bytes   |
| ExceptionPositions  | \[0\], position `p`                                    | 2 bytes   |
| ExceptionValues     | \[0\], the difference `d[0]`                           | 4 bytes   |
| **Total**           |                                                        | **34 bytes** |

To decode, the reader fills `grid` with the frame, 7, and overwrites position 0 with
the stored difference 0. Lane 0 runs from StartValue: `grid[pos(0, 0)]` = `grid[0]` = 0
gives `output[0]` = 0, and `grid[pos(0, 1)]` = `grid[128]` = 7 gives `output[1]` = 7.
Lane 1 runs from its base 441: `grid[pos(1, 0)]` = `grid[1]` = 7 gives
`output[start(1)]` = `output[64]` = 448. Each lane adds 7 per step, so the output is
`7 * i` for every `i`.

## Example 6: Lane Bases of a FastLanes Vector

**Input:** the vector of Example 5, `int32 values[1024]` where `values[i] = 7 * i`.

StartValue is 0. The run bases are `B[m] = values[32 * m - 1] = 224 * m - 7` for `m` from
1 to 31. The consecutive run-base differences are `B[1] - B[0] = 217` and
`B[m] - B[m-1] = 224` for `m` from 2 to 31. A writer takes the smallest, 217, as
`base_frame`. The frame-subtracted packed gaps `g[m] = (B[m] - B[m-1]) - base_frame`
are then 0 followed by thirty values of 7, so `base_width` is 3 and the 31 packed gaps
take `ceil(93 / 8)` = 12 bytes.

| Section     | Content                                         | Size     |
|-------------|-------------------------------------------------|----------|
| base\_frame | 217                                             | 4 bytes  |
| base\_width | 3                                               | 1 byte   |
| gaps        | 0, then 7 thirty times, at 3 bits each          | 12 bytes |
| **Total**   |                                                 | **17 bytes** |

The 12 gap bytes are `f8 ff ff ff ff ff ff ff ff ff ff 1f`. The first byte holds the
packed gap 0 in bits 0 to 2, the first packed gap 7 in bits 3 to 5 and the low 2 bits
of the second in bits 6 and 7. The last byte holds the final 5 bits, all ones, with
three zero padding bits in bits 5 to 7. Unpacked, the same 31 lane bases take 124
bytes. The vector's header is `7 + 4 + 17` = 28 bytes.

## PFOR and DELTA\_BINARY\_PACKED

PFOR and [DELTA\_BINARY\_PACKED](Encodings.md#DELTAENC) both apply to sorted or
sequential data. DELTA\_BINARY\_PACKED always differences; PFOR differences a vector
when the writer chooses the delta mode for it, so one page can difference its sorted
stretches and leave the rest as values. A plain PFOR vector packs each value's distance
from the frame, which is small on a tight cluster with a few outliers.

## Size Calculations

### Vector Size Formula

```
vector_bytes = vector_header_size                       // INT32: 7, INT64: 11
             + (delta_flag ? value_byte_width : 0)      // start value (delta mode only)
             + (fastlanes ? 5 + ceil(31 * base_width / 8) : 0)
                                                        // lane bases (FastLanes delta only)
             + ceil(num_elements * bit_width / 8)       // packed values
             + num_exceptions * 2                       // exception positions (uint16)
             + num_exceptions * value_byte_width        // exception values (4 or 8)
```

`fastlanes` is true for a FastLanes delta vector, whose packed values are then
`128 * bit_width` bytes, the same as the formula gives for its 1024 elements.

### Page Size Formula

```
page_bytes = 7                                   // PFOR header
           + num_vectors * 4                     // offset array
           + sum(vector_bytes for each vector)   // all vectors
```

## Constants Reference

| Constant            | Value   | Description                             |
|---------------------|---------|-----------------------------------------|
| Vector size         | 1024    | Default elements per compressed vector  |
| Min vector size     | 8       | log\_vector\_size 3                     |
| Max vector size     | 32,768  | log\_vector\_size 15                    |
| INT32 max bit width | 32      | Maximum bits for uint32 residual        |
| INT64 max bit width | 64      | Maximum bits for uint64 residual        |
| Max exceptions      | 32,768  | Bounded by the maximum vector size      |
| Stored lane bases   | 31      | Per FastLanes vector; lane 0's base is StartValue |
| Max base width      | 32      | Bits per packed lane-base gap           |
| Delta flag          | 0x80    | Bit 7 of the bit\_width byte            |
| Bit width mask      | 0x7F    | Bits 0-6 of the bit\_width byte         |
