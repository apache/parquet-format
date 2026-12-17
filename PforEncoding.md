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

The key words "MUST", "MUST NOT" and "MAY" in this file are to be interpreted as
described in [RFC 2119](https://www.rfc-editor.org/rfc/rfc2119) and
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
    |  1. FRAME OF REFERENCE (FOR)                             |
    |     frame = a value of the writer's choosing, often min  |
    |     delta[i] = (unsigned)values[i] - (unsigned)frame     |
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
    |     Deltas exceeding mask are exceptions                 |
    |     Replace with 0 placeholder in delta array            |
    +----------------------------------------------------------+
                              |
                              v
    +----------------------------------------------------------+
    |  4. BIT PACKING                                          |
    |     Pack each delta into bit_width bits                  |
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
| 0 | packing_mode | 1 byte | uint8 | Packing mode. MUST be 0 (FOR + bit-packing) |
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

Each vector is self-describing and contains the FOR metadata, bit-packed delta
values, and exception data.

```
+-------------------+-------------------+---------------------+-------------------+
|   PforVectorInfo  |   PackedValues    | ExceptionPositions  | ExceptionValues   |
|   (7B or 11B)     |    (variable)     |     (variable)      |    (variable)     |
+-------------------+-------------------+---------------------+-------------------+
```

Vector header sizes:
| Type   | PforVectorInfo | Total Header |
|--------|----------------|--------------|
| INT32  | 7 bytes        | 7 bytes      |
| INT64  | 11 bytes       | 11 bytes     |

Data section sizes:
| Section             | Size Formula                              | Description                  |
|---------------------|-------------------------------------------|------------------------------|
| PackedValues        | ceil(N * bit\_width / 8)                  | Bit-packed delta values      |
| ExceptionPositions  | num\_exceptions * 2 bytes                 | uint16 indices of exceptions |
| ExceptionValues     | num\_exceptions * value\_byte\_width bytes | Original integer values      |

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
| 0 | frame_of_reference | 4 bytes | int32 | Subtracted from every value in the vector. Any value of the type; see [Frame of Reference](#frame-of-reference). |
| 4 | bit_width | 1 byte | uint8 | Bits per packed delta value in bits 0..6; bit 7 is reserved. Range: \[0, 32\]. |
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
| 0 | frame_of_reference | 8 bytes | int64 | Subtracted from every value in the vector. Any value of the type; see [Frame of Reference](#frame-of-reference). |
| 8 | bit_width | 1 byte | uint8 | Bits per packed delta value in bits 0..6; bit 7 is reserved. Range: \[0, 64\]. |
| 9 | num_exceptions | 2 bytes | uint16 | Number of exception values in this vector. At most the number of elements in the vector. |

Bits 0..6 of `bit_width` hold the width, and bit 7 is reserved. Writers MUST write bit 7
as 0, and readers MUST reject a vector whose bit 7 is set, so that a later revision can
assign the bit.

The width takes seven bits because its range is 0..64 inclusive. A reader that masks
with six bits reads an INT64 vector of width 64 as width 0, which decodes without an
error to a constant vector.

The `num_exceptions` field is unsigned so that its bound, the vector size, is
representable: the maximum vector size is 32768, one past the largest signed 16-bit
value.

#### PackedValues

The FOR-encoded deltas, bit-packed into
`ceil(num_elements_in_vector * bit_width / 8)` bytes. Values are packed from the least
significant bit of each byte to the most significant bit, in the bit order of the
[RLE/Bit-Packing Hybrid](Encodings.md#RLE) encoding.

The packed values are not padded to a multiple of 8 values. When the element count
times `bit_width` is not a multiple of 8, the last byte has unused high bits. A writer
MUST set them to 0, and a reader MUST ignore them.

A writer MUST pack 0 at each exception position as a placeholder. The actual exception
values are stored separately and patched during decoding, and a reader MUST ignore the
packed value at an exception position.

If `bit_width` is 0, no bytes are stored: every delta is zero, so every value not
named as an exception equals `frame_of_reference`.

#### ExceptionPositions

An array of `num_exceptions` little-endian uint16 values, each giving
the 0-based index within the vector of an exception value.

Writers MUST write strictly increasing positions within a vector. A reader MAY reject
a vector whose positions are not strictly increasing. A reader that accepts such a
vector applies the patches in stored order, so a repeated position takes the last of
its values.

#### ExceptionValues

An array of `num_exceptions` values in the original integer type
(4 bytes little-endian for INT32, 8 bytes for INT64), stored in
the same order as the corresponding positions. These are the original
integer values (not FOR offsets).

## Encoding

### Frame of Reference

The frame of reference is subtracted from every value in the vector:

```
delta[i] = (unsigned)values[i] - (unsigned)frame_of_reference
```

Both operands are cast to the unsigned type before the subtraction, so it is modular
and cannot overflow a signed type when the values span a large range (e.g., INT32\_MIN
to INT32\_MAX).

Which frame to use is the writer's choice. Any value of the column's type is
valid: the frame is stored at full width in the vector info, and a reader only adds it
back. With the frame at the minimum, every delta fits without a sign; a writer MAY use
the minimum.

A writer MAY also choose a frame above the minimum. With the frame at the minimum,
no value lies below the frame, so one value far below a tight cluster sets the bit width
to the whole distance from the cluster. With the frame on the cluster, the width covers
the cluster's spread and the low values become exceptions. A value below the frame wraps
under the modular subtraction to a delta too large for `bit_width`, the same test a
value above the packed window fails, so it is stored as an ordinary exception holding
the original value. Exceptions carry no sign or direction.

A reader needs no extra step: the [decoding](#decoding) steps add the frame and then
overwrite the exception positions, which gives the same values wherever the frame sits.
Two writers MAY choose different frames for the same input, and both pages decode to the
same values.

A writer costs a frame candidate with the same expression the
[cost model](#cost-model-bit-width-selection-informative) applies to the deltas it
produces, so the frame and the width are chosen together. This specification does not
prescribe how a writer enumerates candidates.

### Cost-Model Bit Width Selection (informative)

The cost model evaluates every candidate bit width and selects the one that
minimizes total encoded size. Plain FOR encoding instead uses the bit width of the
maximum delta. It is informative, not
normative: a writer MAY pack at any width from 0 to the type's maximum, since a
reader decodes every width the same way, and the model below is one way to find a
small encoding.

**Algorithm:**

1. Build a histogram `H[b]` where `H[b]` = number of deltas requiring exactly
   `b` bits (using `bits_required(delta) = ceil(log2(delta + 1))`, with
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
2. For each delta where `delta[i] > mask`:
   * Record the position `i` in the exception positions array.
   * Record the original value `values[i]` in the exception values array.
   * Replace `delta[i]` with 0 in the delta array (placeholder for bit-packing).

### Bit-Packing

Pack the deltas (with exception placeholders set to 0) using `bit_width` bits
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
    |     values[i] = delta[i] + frame_of_reference            |
    +----------------------------------------------------------+
                              |
                              v
    +----------------------------------------------------------+
    |  3. PATCH EXCEPTIONS                                     |
    |     values[pos[j]] = exception_values[j]                 |
    +----------------------------------------------------------+
                              |
                              v
                  Output: Original integer array
```

For each vector, read PforVectorInfo from the vector header, then run the steps the
diagram shows:

1. Unpack `bit_width`-bit unsigned integers from PackedValues.
2. Add `frame_of_reference` to each unpacked integer, modulo 2^(8 * value\_byte\_width).
3. Patch exceptions: for each (position, value) in the exception arrays,
   overwrite the decoded output at that position with the stored value, in stored
   order.

**Special case:** If `bit_width == 0` and `num_exceptions == 0`, all values
equal `frame_of_reference`. Fill the output array and return.

### Reader Validation

A PFOR page is read from bytes that can be truncated or corrupt, and the fields below
size the reads and writes that follow them. A reader MUST reject a page in which any of
the following holds, rather than derive a length from the field and continue:

| Check | Field |
|-------|-------|
| Fewer than 7 bytes remain for the PFOR header | -- |
| `packing_mode` is not 0 | packing_mode |
| `value_byte_width` disagrees with the column's physical type | value_byte_width |
| `log_vector_size` is outside \[3, 15\] | log_vector_size |
| `num_elements` is negative, or exceeds the `num_values` of the data page header | num_elements |
| The offset array for `ceil(num_elements / vector_size)` vectors does not fit in the page | -- |
| The page has vectors and its first offset is not `num_vectors * 4`, an offset is not larger than the one before it, or `7 + offset` is at or past the end of the page (offsets count from the end of the PFOR header) | offset array |
| Fewer bytes remain than the vector header needs | -- |
| Bit 7 of `bit_width` is set, or `bit_width` exceeds 32 for INT32 or 64 for INT64 | bit_width |
| `num_exceptions` exceeds the number of elements in the vector | num_exceptions |
| The packed values and the exception sections do not fit in the bytes that remain | bit_width, num_exceptions |
| Any exception position is at or past the vector's element count | exception positions |

`bit_width` and `num_exceptions` need explicit range checks because neither produces a
short read when it is wrong: each still names a length the reader can act on. An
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

## Example 1: Integer Keys with an Outlier

**Input:** `int32 values[8] = { 100, 102, 101, 103, 100, 99, 50000, 104 }`

**Step 1: Frame of Reference**

min\_val = 99, deltas = \[1, 3, 2, 4, 1, 0, 49901, 5\]

**Step 2: Cost Model**

| Bit Width | Packing Cost | Exceptions | Exception Cost | Total Cost |
|-----------|-------------|------------|----------------|------------|
| 3         | 24 bits     | 1          | 48 bits        | 72 bits    |
| 16        | 128 bits    | 0          | 0 bits         | 128 bits   |

The cost model selects bit\_width = 3 (72 bits < 128 bits).

**Step 3: Exception Extraction**

mask = 7 (for bit\_width = 3). Value 50000 at index 6 has delta 49901 > 7.
* Exception position: \[6\]
* Exception value: \[50000\] (original value)
* Delta array with placeholder: \[1, 3, 2, 4, 1, 0, **0**, 5\]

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

min\_val = 1000, max\_delta = 255, bit\_width = 8 (same as plain FOR).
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
| Max delta     | 2,190       | 2,453,005 - 2,450,815                       |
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
minimum the deltas reach 37,983, which 12 bits cannot hold.

## PFOR and DELTA\_BINARY\_PACKED

[DELTA\_BINARY\_PACKED](Encodings.md#DELTAENC) packs the differences between
successive values, which are small on sorted or sequential data. PFOR packs each value's
distance from the frame of reference, which is small on a tight cluster with a few
outliers; it does not difference successive values.

## Size Calculations

### Vector Size Formula

```
vector_bytes = vector_header_size                           // INT32: 7, INT64: 11
             + ceil(num_elements * bit_width / 8)           // packed values
             + num_exceptions * 2                           // exception positions (uint16)
             + num_exceptions * value_byte_width            // exception values (4 or 8)
```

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
| INT32 max bit width | 32      | Maximum bits for uint32 delta           |
| INT64 max bit width | 64      | Maximum bits for uint64 delta           |
| Max exceptions      | 32,768  | Bounded by the maximum vector size      |
