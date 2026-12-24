Zbir brojeva u asembleru

Napiši NASM program (32-bitni, kao u SASM-u, sa `io.inc`) koji učitava listu celih brojeva i ispisuje njihov zbir.

Ulaz: u prvom redu je broj n, koliko brojeva sledi. U svakom od sledećih n redova nalazi se po jedan ceo broj. Zbir staje u 32-bitni registar.

Izlaz: jedan red sa zbirom tih n brojeva.

Primer ulaza:

3
1
2
3

Primer izlaza:

6

Ako je n jednako 0, zbir je 0. Za čitanje koristi `GET_DEC`, za ispis `PRINT_DEC` i `NEWLINE`.
