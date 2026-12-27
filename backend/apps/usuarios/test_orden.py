from django.test import TestCase

from apps.usuarios.models import User, clave_alfabetica


class OrdenPorApellidoTests(TestCase):
    def test_nombre_con_apellidos_primero_y_orden(self):
        for i, (nombres, apellidos) in enumerate(
            [("Samuel", "Bazurto Proaño"), ("Ana", "Almache Ruiz"), ("Diego", "Alarcon Merelo")]
        ):
            User.objects.create_user(
                username=str(i), email=f"{i}@x.ec", first_name=nombres, last_name=apellidos
            )
        self.assertEqual(
            [str(u) for u in User.objects.all()],
            ["Alarcon Merelo Diego", "Almache Ruiz Ana", "Bazurto Proaño Samuel"],
        )
        self.assertEqual(
            sorted(["Zambrano", "Álvarez", "Bravo"], key=clave_alfabetica),
            ["Álvarez", "Bravo", "Zambrano"],
        )
