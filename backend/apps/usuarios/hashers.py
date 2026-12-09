from django.contrib.auth.hashers import PBKDF2PasswordHasher

# Las claves temporales (la cédula) se guardan con pocas iteraciones para que
# restablecer cientos de cuentas sea rápido.
TEMPORARY_ITERATIONS = 20_000


class PBKDF2PasswordHasher(PBKDF2PasswordHasher):
    """Igual que el predeterminado, pero no recifra la clave temporal al ingresar.

    Esa clave se cambia obligatoriamente en el primer ingreso y ahí se cifra con la
    fortaleza normal. Recifrarla antes duplicaba el costo de procesador cuando todo un
    curso inicia sesión a la vez.
    """

    def must_update(self, encoded):
        if self.decode(encoded)["iterations"] == TEMPORARY_ITERATIONS:
            return False
        return super().must_update(encoded)
